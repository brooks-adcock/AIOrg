import { execFileSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import path from 'node:path'

import { test, expect, type APIRequestContext, type Page } from '@playwright/test'

test.setTimeout(300_000)

const API_BASE = process.env.E2E_API_URL || 'http://localhost:8888'
const CUSTOMER_UI = process.env.E2E_BASE_URL || 'http://localhost:3000'
const BACKOFFICE_UI = process.env.E2E_BACKOFFICE_URL || 'http://localhost:3002'

const NON_ADMIN_USER = 'e2e-alice'
const NON_ADMIN_GROUP = 'sales'

const DOGFOOD_TOKEN_BALANCE = 5_000_000
const GROWTH_PACK_TOKENS = 5_250_000
const TAVUS_VIDEO_RATE_ORIGINAL = '0.0055'

const E2E_RATE_REASON = 'E2E Playwright rate override (restore after)'
const E2E_MARGIN_REASON = 'E2E Playwright tenant margin override'
const E2E_MARGIN_CLEAR_REASON = 'E2E Playwright clear tenant margin'
const E2E_ADJUST_REASON = 'E2E Playwright manual token adjustment'
const E2E_FLAG_REASON = 'E2E Playwright flag tenant for deletion'
const E2E_RESTORE_REASON = 'E2E Playwright restore tenant to active'

const PACK_IDS = ['starter_100', 'growth_500', 'scale_2000', 'enterprise_10000'] as const

function uniqueStripeEventId(prefix: string): string {
  return `${prefix}_${Date.now()}_${randomBytes(4).toString('hex')}`
}

function parseDisplayedInteger(text: string): number {
  const digits = text.replace(/[^\d]/g, '')
  return digits.length > 0 ? Number(digits) : 0
}

async function seedDogfoodReset(
  _request: APIRequestContext,
): Promise<{ tenant_id: string }> {
  const pyCode =
    "import json, sys; sys.path.insert(0, '/app/code'); from aiorg.seed import seed_dogfood; print(json.dumps(seed_dogfood(reset=True)))"
  let stdout = ''
  try {
    stdout = execFileSync('docker', ['exec', '-i', 'aiorg-api-1', 'python', '-c', pyCode], {
      encoding: 'utf-8',
    })
  } catch {
    const apiCodeDir = path.resolve(process.cwd(), '../../api/code')
    stdout = execFileSync(
      'python3',
      [
        '-c',
        `import json, sys; sys.path.insert(0, ${JSON.stringify(apiCodeDir)}); from aiorg.seed import seed_dogfood; print(json.dumps(seed_dogfood(reset=True)))`,
      ],
      { encoding: 'utf-8' },
    )
  }
  const lines = stdout.trim().split('\n')
  const body = JSON.parse(lines[lines.length - 1] ?? '{}') as { tenant_id: string }
  expect(body.tenant_id).toBeTruthy()
  return body
}

async function postCheckoutCompletedWebhook(
  request: APIRequestContext,
  args: {
    tenantId: string
    sessionId: string
    packId: string
    amountTotalCents: number
  },
): Promise<void> {
  const payload = {
    id: uniqueStripeEventId('evt_e2e_checkout'),
    type: 'checkout.session.completed',
    data: {
      object: {
        id: args.sessionId,
        mode: 'payment',
        payment_status: 'paid',
        amount_total: args.amountTotalCents,
        metadata: {
          tenant_id: args.tenantId,
          pack_id: args.packId,
        },
      },
    },
  }
  const response = await request.post(`${API_BASE}/v1/webhooks/stripe`, {
    headers: { 'Content-Type': 'application/json' },
    data: payload,
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  const body = (await response.json()) as { credit?: { credited?: boolean } }
  expect(body.credit?.credited).toBeTruthy()
}

type DevIdentity = { userId: string; groupSlug: string }

function devIdentityHeaders(identity?: DevIdentity): Record<string, string> | undefined {
  if (!identity) return undefined
  return {
    'X-Tenant-Slug': 'dogfood',
    'X-Dev-User-Id': identity.userId,
    'X-Dev-Group-Slug': identity.groupSlug,
  }
}

/** Attach optional dev identity headers on API calls without reshaping responses. */
async function installUiApiRoutes(page: Page, identity?: DevIdentity): Promise<void> {
  const extraHeaders = devIdentityHeaders(identity)
  if (!extraHeaders) return

  await page.route(`${API_BASE}/**`, async (route) => {
    const headers = { ...route.request().headers(), ...extraHeaders }
    await route.continue({ headers })
  })
}

async function waitForOperationalMap(page: Page, identity?: DevIdentity): Promise<void> {
  await installUiApiRoutes(page, identity)
  await page.goto(CUSTOMER_UI)
  await page.locator('.react-flow__node').first().waitFor({ state: 'visible', timeout: 60_000 })
}

async function openUsageBilling(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Usage & Billing' }).click()
  await expect(page.getByRole('heading', { name: 'Usage & Billing' })).toBeVisible({
    timeout: 30_000,
  })
  await expect(page.getByTestId('billing-token-balance')).toBeVisible({ timeout: 30_000 })
}

async function refreshBilling(page: Page): Promise<void> {
  const overviewRefresh = page.waitForResponse(
    (res) => res.url().includes('/v1/billing/overview') && res.request().method() === 'GET',
  )
  await page.getByRole('button', { name: 'Refresh' }).click()
  await overviewRefresh
}

async function assertNoPciOrCogsLeakage(page: Page): Promise<void> {
  const bodyText = await page.locator('body').innerText()
  expect(bodyText.toLowerCase()).not.toContain('raw_cost_usd')
  await expect(page.locator('input[autocomplete="cc-number"]')).toHaveCount(0)
  await expect(page.locator('input[name*="card" i]')).toHaveCount(0)
  await expect(page.getByLabel(/card number|cvc|security code/i)).toHaveCount(0)
}

test.describe.configure({ mode: 'serial' })

test.describe('Billing & backoffice E2E', () => {
  let tenantId = ''

  test.beforeAll(async ({ request }) => {
    const seed = await seedDogfoodReset(request)
    tenantId = seed.tenant_id
  })

  test.afterAll(async ({ request }) => {
    await seedDogfoodReset(request)
  })

  test('customer Usage & Billing — admin surface, packs, settings, usage', async ({ page }) => {
    await waitForOperationalMap(page)
    await openUsageBilling(page)

    const balanceCard = page.getByTestId('billing-token-balance')
    await expect(balanceCard).toContainText('AIOrg Tokens')
    expect(parseDisplayedInteger(await balanceCard.innerText())).toBe(DOGFOOD_TOKEN_BALANCE)

    const packsSection = page.getByTestId('billing-packs-section')
    await expect(packsSection).toBeVisible()
    for (const packId of PACK_IDS) {
      await expect(page.getByTestId(`buy-pack-${packId}`)).toBeVisible()
    }
    await expect(page.getByTestId('custom-amount-input')).toBeVisible()
    await expect(page.getByTestId('buy-pack-custom')).toBeVisible()

    await expect(page.getByTestId('auto-reload-toggle')).toBeVisible()
    await expect(page.getByTestId('auto-reload-threshold-input')).toBeVisible()
    await expect(page.getByTestId('auto-reload-pack-select')).toBeVisible()
    await expect(page.getByTestId('save-billing-settings-btn')).toBeEnabled()

    await expect(page.getByTestId('billing-usage-breakdown')).toBeVisible()
    await expect(page.getByTestId('billing-ledger-table')).toBeVisible()

    await assertNoPciOrCogsLeakage(page)
  })

  test('customer Usage & Billing — non-admin read-only gating', async ({ page }) => {
    await waitForOperationalMap(page, {
      userId: NON_ADMIN_USER,
      groupSlug: NON_ADMIN_GROUP,
    })
    await openUsageBilling(page)

    await expect(page.getByTestId('billing-readonly-banner')).toBeVisible({
      timeout: 30_000,
    })
    await expect(page.getByTestId('buy-pack-starter_100')).toBeDisabled()
    await expect(page.getByTestId('save-billing-settings-btn')).toBeDisabled()
  })

  test('customer — growth pack checkout session and webhook credit', async ({ page, request }) => {
    const seed = await seedDogfoodReset(request)
    tenantId = seed.tenant_id

    await waitForOperationalMap(page)
    await openUsageBilling(page)

    const balanceBefore = parseDisplayedInteger(
      await page.getByTestId('billing-token-balance').innerText(),
    )
    expect(balanceBefore).toBe(DOGFOOD_TOKEN_BALANCE)

    const checkoutResponsePromise = page.waitForResponse(
      (res) =>
        res.url().includes('/v1/billing/checkout-session') && res.request().method() === 'POST',
    )
    await page.getByTestId('buy-pack-growth_500').click()
    const checkoutResponse = await checkoutResponsePromise
    expect(checkoutResponse.ok()).toBeTruthy()

    const checkoutBody = (await checkoutResponse.json()) as {
      url?: string
      session_id?: string
      pack?: { pack_id: string; tokens_granted: number }
    }
    expect(checkoutBody.url ?? '').toMatch(/^https:\/\/checkout\.stripe\.com\//)
    expect(checkoutBody.session_id).toBeTruthy()
    expect(checkoutBody.pack?.pack_id).toBe('growth_500')
    expect(checkoutBody.pack?.tokens_granted).toBe(GROWTH_PACK_TOKENS)

    await postCheckoutCompletedWebhook(request, {
      tenantId,
      sessionId: checkoutBody.session_id!,
      packId: 'growth_500',
      amountTotalCents: 50_000,
    })

    await refreshBilling(page)
    await expect
      .poll(async () =>
        parseDisplayedInteger(await page.getByTestId('billing-token-balance').innerText()),
      )
      .toBe(balanceBefore + GROWTH_PACK_TOKENS)
    await expect(page.getByTestId('billing-ledger-table')).toContainText('Checkout')
  })

  test('Ception Labs backoffice — overview, rates, tenants, audit', async ({ page }) => {
    await page.goto(BACKOFFICE_UI)
    await expect(page.getByRole('heading', { name: 'Ception Labs Backoffice' })).toBeVisible({
      timeout: 60_000,
    })
    await expect(page.getByText('Brooks Adcock')).toBeVisible()
    await expect(page.getByText('brooks@ceptionlabs.ai')).toBeVisible()

    await expect(page.getByTestId('backoffice-tab-overview')).toBeVisible()
    await page.getByTestId('backoffice-tab-overview').click()
    await expect(page.getByText('Prepaid Cash Collected')).toBeVisible()
    await expect(page.getByText('Realized Gross Profit')).toBeVisible()
    await expect(page.getByTestId('backoffice-aws-billing')).toBeVisible()
    await expect(
      page.getByText(/Project=aiorg · aiorg-prod-monthly · \$50\.00 \/ month/),
    ).toBeVisible()

    await page.getByTestId('backoffice-tab-rates').click()
    const ratesTable = page.getByTestId('backoffice-rates-table')
    await expect(ratesTable).toBeVisible()
    for (const meterKey of [
      'anthropic:claude-sonnet-4-6:input',
      'tavus:video_seconds',
      'aws:lambda_gb_seconds',
      'aws:document_commit',
    ]) {
      await expect(ratesTable).toContainText(meterKey)
    }

    await page.getByTestId('sync-rates-btn').click()
    await expect(page.getByTestId('backoffice-status-banner')).toBeVisible({ timeout: 30_000 })

    await page.getByTestId('edit-rate-tavus:video_seconds').click()
    await page.getByTestId('rate-cost-input').fill('0.006')
    await page.getByTestId('rate-reason-input').fill(E2E_RATE_REASON)
    await page.getByTestId('save-rate-btn').click()
    await expect(page.getByTestId('backoffice-status-banner')).toContainText(/saved|updated|sync/i, {
      timeout: 30_000,
    })

    await page.getByTestId('edit-rate-tavus:video_seconds').click()
    await page.getByTestId('rate-cost-input').fill(TAVUS_VIDEO_RATE_ORIGINAL)
    await page.getByTestId('rate-reason-input').fill(`${E2E_RATE_REASON} restore`)
    await page.getByTestId('save-rate-btn').click()
    await expect(page.getByTestId('backoffice-status-banner')).toBeVisible({ timeout: 30_000 })

    await page.getByTestId('backoffice-tab-tenants').click()
    await expect(page.getByTestId('backoffice-tenants-table')).toBeVisible()
    await page.getByTestId('select-tenant-dogfood').click()
    await expect(page.getByTestId('backoffice-tenant-detail')).toBeVisible()

    await page.getByTestId('tenant-margin-input').fill('12.5')
    await page.getByTestId('tenant-margin-reason-input').fill(E2E_MARGIN_REASON)
    await page.getByTestId('save-tenant-margin-btn').click()
    await expect(page.getByTestId('backoffice-status-banner')).toContainText('margin', {
      timeout: 30_000,
    })

    await page.getByTestId('tenant-margin-reason-input').fill(E2E_MARGIN_CLEAR_REASON)
    await expect(page.getByTestId('clear-tenant-margin-btn')).toBeEnabled()
    await page.getByTestId('clear-tenant-margin-btn').click()
    await expect(page.getByTestId('backoffice-status-banner')).toBeVisible({ timeout: 30_000 })

    await page.getByTestId('adjust-tokens-input').fill('1000')
    await page.getByTestId('adjust-tokens-reason-input').fill(E2E_ADJUST_REASON)
    await page.getByTestId('apply-adjust-tokens-btn').click()
    await expect(page.getByTestId('backoffice-status-banner')).toContainText('Token', {
      timeout: 30_000,
    })

    await page.getByTestId('lifecycle-reason-input').fill(E2E_FLAG_REASON)
    await expect(page.getByTestId('flag-deletion-btn')).toBeEnabled()
    await page.getByTestId('flag-deletion-btn').click()
    await expect(page.getByTestId('backoffice-tenant-detail')).toContainText('flagged for deletion', {
      timeout: 30_000,
    })

    await page.getByTestId('lifecycle-reason-input').fill(E2E_RESTORE_REASON)
    await expect(page.getByTestId('restore-tenant-btn')).toBeEnabled()
    await page.getByTestId('restore-tenant-btn').click()
    await expect(page.getByTestId('backoffice-tenant-detail')).toContainText('active', {
      timeout: 30_000,
    })

    await page.getByTestId('backoffice-tab-audit').click()
    const auditTable = page.getByTestId('backoffice-audit-table')
    await expect(auditTable).toBeVisible({ timeout: 30_000 })
    for (const reason of [
      E2E_RATE_REASON,
      E2E_MARGIN_REASON,
      E2E_MARGIN_CLEAR_REASON,
      E2E_ADJUST_REASON,
      E2E_FLAG_REASON,
      E2E_RESTORE_REASON,
    ]) {
      await expect(auditTable).toContainText(reason)
    }
  })
})