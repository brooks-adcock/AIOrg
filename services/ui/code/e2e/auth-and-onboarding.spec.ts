import { randomBytes } from 'node:crypto'

import { test, expect, type APIRequestContext, type Page } from '@playwright/test'

test.setTimeout(180_000)

const API_BASE = process.env.E2E_API_URL || 'http://localhost:8888'
const CUSTOMER_UI = process.env.E2E_BASE_URL || 'http://localhost:3000'
const BACKOFFICE_UI = process.env.E2E_BACKOFFICE_URL || 'http://localhost:3002'

const STAFF_EMAIL = 'brooks@ceptionlabs.ai'
const DEFAULT_STARTER_TOKENS = 1_000_000
const E2E_STARTER_TOKENS = 1_250_000

const E2E_SIGNUP_SETTINGS_REASON = 'E2E starter token update'
const E2E_CREATE_TENANT_REASON = 'E2E EA onboarding'
const E2E_RESTORE_STARTER_TOKENS_REASON = 'E2E restore default starter tokens'
const E2E_FLAG_PURGE_REASON = 'E2E purge test tenant after onboarding flows'

type GraphNode = {
  id: string
  node_type: 'agent' | 'context'
  slug?: string
  is_enabled?: boolean
}

type GraphEdge = { source: string; target: string }

function staffHeaders(): Record<string, string> {
  return { 'X-Backoffice-Staff': STAFF_EMAIL }
}

function tenantDevAdminHeaders(tenantSlug: string): Record<string, string> {
  return { 'X-Tenant-Slug': tenantSlug, 'X-Dev-User-Id': 'dev-admin' }
}

function parseDisplayedInteger(text: string): number {
  const digits = text.replace(/[^\d]/g, '')
  return digits.length > 0 ? Number(digits) : 0
}

async function restoreDefaultStarterTokens(request: APIRequestContext): Promise<void> {
  const response = await request.patch(`${API_BASE}/v1/backoffice/signup-settings`, {
    headers: staffHeaders(),
    data: {
      default_starter_tokens: DEFAULT_STARTER_TOKENS,
      reason: E2E_RESTORE_STARTER_TOKENS_REASON,
    },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
}

async function waitForOperationalMap(page: Page): Promise<void> {
  await page.locator('.react-flow__node').first().waitFor({ state: 'visible', timeout: 60_000 })
}

async function openUserDevSwitcher(page: Page): Promise<void> {
  await page.getByTestId('user-dev-switcher').click()
}

async function selectDevPersona(page: Page, personaTestId: string): Promise<void> {
  await openUserDevSwitcher(page)
  await page.getByTestId(personaTestId).click()
  await page.keyboard.press('Escape')
}

async function selectDevTenant(page: Page, tenantSlug: string): Promise<void> {
  await openUserDevSwitcher(page)
  const tenantOption = page.getByTestId(`dev-tenant-${tenantSlug}`)
  await tenantOption.scrollIntoViewIfNeeded()
  await tenantOption.click()
  await page.keyboard.press('Escape')
}

async function openUsersAccess(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Users & Access' }).click()
  await expect(page.getByRole('heading', { name: 'Users & Access' })).toBeVisible({
    timeout: 15_000,
  })
}

async function openUsageBilling(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Usage & Billing' }).click()
  await expect(page.getByRole('heading', { name: 'Usage & Billing' })).toBeVisible({
    timeout: 15_000,
  })
  await expect(page.getByTestId('billing-token-balance')).toBeVisible({ timeout: 15_000 })
}

async function openBackofficeTenantsTab(page: Page): Promise<void> {
  await page.goto(BACKOFFICE_UI)
  await expect(page.getByTestId('backoffice-staff-switcher')).toBeVisible({ timeout: 15_000 })
  await page.getByTestId('backoffice-tab-tenants').click()
  await expect(page.getByTestId('backoffice-tenants-table')).toBeVisible({ timeout: 15_000 })
}

function graphNodes(graph: Record<string, unknown>): GraphNode[] {
  const bucket = graph.nodes
  if (!Array.isArray(bucket)) return []
  return bucket.filter(
    (row): row is GraphNode =>
      typeof row === 'object' &&
      row !== null &&
      'id' in row &&
      typeof (row as GraphNode).id === 'string' &&
      'node_type' in row,
  )
}

function graphEdges(graph: Record<string, unknown>): GraphEdge[] {
  const bucket = graph.edges
  if (!Array.isArray(bucket)) return []
  return bucket.filter(
    (row): row is GraphEdge =>
      typeof row === 'object' &&
      row !== null &&
      'source' in row &&
      'target' in row &&
      typeof (row as GraphEdge).source === 'string' &&
      typeof (row as GraphEdge).target === 'string',
  )
}

async function assertCleanStarterGraph(
  request: APIRequestContext,
  tenantSlug: string,
): Promise<void> {
  const response = await request.get(`${API_BASE}/v1/graph`, {
    headers: tenantDevAdminHeaders(tenantSlug),
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  const graph = (await response.json()) as Record<string, unknown>

  const nodes = graphNodes(graph)
  const edges = graphEdges(graph)
  expect(nodes.length).toBeGreaterThan(0)
  expect(edges.length).toBeGreaterThan(0)

  const agents = nodes.filter((node) => node.node_type === 'agent')
  expect(agents.length).toBeGreaterThan(0)

  const supervisors = agents.filter((node) => node.slug === 'agent-supervisor')
  expect(supervisors).toHaveLength(1)
  expect(supervisors[0]?.is_enabled).toBe(true)

  for (const agent of agents) {
    if (agent.slug === 'agent-supervisor') continue
    expect(agent.is_enabled).toBe(false)
  }
}

test.describe.serial('Auth, onboarding & Users & Access E2E', () => {
  const suffix = `${Date.now()}-${randomBytes(3).toString('hex')}`
  const tenantSlug = `e2e-acme-${suffix}`
  const tenantName = `Acme E2E ${suffix}`
  const founderEmail = 'founder@acme.example'

  test.afterAll(async ({ request }) => {
    await restoreDefaultStarterTokens(request)
  })

  test('AC3: zero-click local login, dev switcher personas, sign out & sign in', async ({
    page,
  }) => {
    await page.goto(CUSTOMER_UI)
    await waitForOperationalMap(page)

    await expect(page.getByTestId('active-tenant-badge')).toContainText('dogfood', {
      timeout: 15_000,
    })
    await expect(page.getByTestId('user-dev-switcher')).toContainText('dev-admin', {
      timeout: 15_000,
    })
    expect(await page.locator('.react-flow__node').count()).toBeGreaterThan(0)

    await selectDevPersona(page, 'dev-persona-alice@dogfood.local')
    await openUsersAccess(page)
    await expect(page.getByTestId('team-members-card')).toHaveCount(0)
    await expect(page.getByText('My Access', { exact: true })).toBeVisible({ timeout: 15_000 })

    await selectDevPersona(page, 'dev-persona-dev-admin')
    await openUsersAccess(page)
    await expect(page.getByTestId('team-members-card')).toBeVisible({ timeout: 15_000 })

    await openUserDevSwitcher(page)
    await page.getByTestId('sign-out-button').click()
    await expect(page.getByTestId('local-signin-card')).toBeVisible({ timeout: 15_000 })
    await page.getByTestId('signin-persona-dev-admin').click()
    await waitForOperationalMap(page)
    await expect(page.getByTestId('user-dev-switcher')).toContainText('dev-admin', {
      timeout: 15_000,
    })
  })

  test('AC4–AC5: backoffice signup settings & EA tenant creation', async ({ page }) => {
    await openBackofficeTenantsTab(page)

    const signupCard = page.getByTestId('backoffice-signup-settings-card')
    await expect(signupCard).toBeVisible({ timeout: 15_000 })
    await page.getByTestId('signup-default-tokens-input').fill(String(E2E_STARTER_TOKENS))
    await page.getByTestId('signup-settings-reason-input').fill(E2E_SIGNUP_SETTINGS_REASON)
    await page.getByTestId('save-signup-settings-btn').click()
    await expect(page.getByTestId('backoffice-status-banner')).toBeVisible({ timeout: 15_000 })

    const tokensInput = page.getByTestId('create-tenant-tokens-input')
    await expect(tokensInput).toHaveValue(String(E2E_STARTER_TOKENS), { timeout: 15_000 })

    await page.getByTestId('create-tenant-name-input').fill(tenantName)
    await page.getByTestId('create-tenant-slug-input').fill(tenantSlug)
    await page.getByTestId('create-tenant-admin-email-input').fill(founderEmail)
    await page.getByTestId('create-tenant-reason-input').fill(E2E_CREATE_TENANT_REASON)
    await page.getByTestId('create-tenant-submit-btn').click()

    const tenantRowButton = page.getByTestId(`select-tenant-${tenantSlug}`)
    await expect(tenantRowButton).toBeVisible({ timeout: 60_000 })
    await tenantRowButton.click()

    const tenantsTable = page.getByTestId('backoffice-tenants-table')
    await expect(tenantsTable).toContainText('1,250,000', { timeout: 15_000 })

    const auth0Org = page.getByTestId('tenant-detail-auth0-org-id')
    await expect(auth0Org).toBeVisible({ timeout: 15_000 })
    const orgId = (await auth0Org.innerText()).trim()
    expect(orgId).toMatch(/^org_/)
  })

  test('AC4: clean starter graph, CRM, and billing on new EA tenant', async ({ page, request }) => {
    await page.goto(CUSTOMER_UI)
    await waitForOperationalMap(page)

    await selectDevTenant(page, tenantSlug)
    await expect(page.getByTestId('active-tenant-badge')).toContainText(tenantSlug, {
      timeout: 15_000,
    })
    await expect(page.locator('.react-flow__node').first()).toBeVisible({ timeout: 15_000 })
    expect(await page.locator('.react-flow__node').count()).toBeGreaterThan(0)

    await assertCleanStarterGraph(request, tenantSlug)

    const crmResponse = await request.get(`${API_BASE}/v1/crm/accounts`, {
      headers: tenantDevAdminHeaders(tenantSlug),
    })
    expect(crmResponse.ok(), await crmResponse.text()).toBeTruthy()
    const crmBody = (await crmResponse.json()) as { totals?: { account_count?: number } }
    expect(crmBody.totals?.account_count ?? 0).toBe(0)

    await openUsageBilling(page)
    const balanceCard = page.getByTestId('billing-token-balance')
    expect(parseDisplayedInteger(await balanceCard.innerText())).toBe(E2E_STARTER_TOKENS)

    const usageSection = page.getByTestId('billing-usage-breakdown')
    await expect(usageSection).toBeVisible({ timeout: 15_000 })
    await expect(usageSection).toContainText(/No usage recorded|0/i, { timeout: 15_000 })

    const overviewResponse = await request.get(`${API_BASE}/v1/billing/overview`, {
      headers: tenantDevAdminHeaders(tenantSlug),
    })
    expect(overviewResponse.ok(), await overviewResponse.text()).toBeTruthy()
    const overview = (await overviewResponse.json()) as {
      billing?: { token_balance?: number | string }
      usage_summary?: { total_aiorg_tokens?: number | string }
    }
    expect(Number(overview.billing?.token_balance)).toBe(E2E_STARTER_TOKENS)
    const totalBurn = overview.usage_summary?.total_aiorg_tokens
    if (totalBurn !== undefined) {
      expect(Number(totalBurn)).toBe(0)
    }
  })

  test('AC6–AC8: invitations, IdP claims, SSO, and backoffice purge cleanup', async ({
    page,
    request,
  }) => {
    await page.goto(CUSTOMER_UI)
    await waitForOperationalMap(page)
    await selectDevTenant(page, tenantSlug)
    await openUsersAccess(page)

    const teamMembers = page.getByTestId('team-members-card')
    await expect(teamMembers).toBeVisible({ timeout: 15_000 })
    await expect(teamMembers).toContainText(founderEmail)

    await page.getByTestId('invite-member-button').click()
    await expect(page.getByTestId('invite-email-input')).toBeVisible({ timeout: 15_000 })
    await page.getByTestId('invite-email-input').fill('revops@acme.example')
    await page.getByTestId('invite-group-sales').check()
    await page.getByTestId('submit-invite-button').click()
    await expect(teamMembers).toContainText('revops@acme.example', { timeout: 15_000 })

    const revopsInvitation = page.getByTestId('invitation-row-revops@acme.example')
    await revopsInvitation.getByRole('button', { name: 'Revoke' }).click()
    await expect(revopsInvitation).toContainText(/revoked/i, { timeout: 15_000 })

    const salesGroupCard = page.getByTestId('rbac-group-card-sales')
    await salesGroupCard.getByTestId('group-idp-name-sales').fill('okta-sales')
    await salesGroupCard.getByRole('button', { name: 'Save Changes' }).click()

    await expect
      .poll(async () => {
        const groupsResponse = await request.get(`${API_BASE}/v1/rbac/groups`, {
          headers: tenantDevAdminHeaders(tenantSlug),
        })
        if (!groupsResponse.ok()) return ''
        const body = (await groupsResponse.json()) as {
          groups?: Array<{ slug?: string; idp_group_name?: string | null }>
        }
        const sales = body.groups?.find((group) => group.slug === 'sales')
        return sales?.idp_group_name ?? ''
      })
      .toBe('okta-sales')

    const ssoCard = page.getByTestId('enterprise-sso-card')
    await expect(ssoCard).toBeVisible({ timeout: 15_000 })
    await page.getByTestId('add-sso-connection-button').click()
    await page.getByTestId('sso-display-name-input').fill('Acme Okta SAML')
    await page.getByTestId('sso-name-input').fill(`acme-okta-${suffix}`)
    await page.getByTestId('sso-strategy-select').selectOption('samlp')
    await page.getByTestId('sso-domains-input').fill('acme.example')
    await page.getByTestId('submit-sso-connection-button').click()

    await expect(ssoCard.locator('[data-testid^="sso-ticket-url-"]').first()).toBeVisible({
      timeout: 30_000,
    })
    await expect(ssoCard.locator('[data-testid^="sso-status-"]').first()).toBeVisible({
      timeout: 15_000,
    })

    const toggleSso = ssoCard.locator('[data-testid^="toggle-sso-"]').first()
    await toggleSso.click()
    await expect(ssoCard.locator('[data-testid^="sso-status-"]').first()).toBeVisible({
      timeout: 15_000,
    })

    const deleteSso = ssoCard.locator('[data-testid^="delete-sso-"]').first()
    await deleteSso.click()
    await expect(ssoCard.locator('[data-testid^="sso-ticket-url-"]')).toHaveCount(0, {
      timeout: 30_000,
    })

    try {
      await openBackofficeTenantsTab(page)
      await page.getByTestId(`select-tenant-${tenantSlug}`).click()
      await expect(page.getByTestId('backoffice-tenant-detail')).toBeVisible({ timeout: 15_000 })

      await page.getByTestId('lifecycle-reason-input').fill(E2E_FLAG_PURGE_REASON)
      await page.getByTestId('flag-deletion-btn').click()
      await expect(page.getByTestId('backoffice-tenant-detail')).toContainText(
        'flagged for deletion',
        { timeout: 15_000 },
      )

      await page.getByTestId('lifecycle-reason-input').fill(E2E_FLAG_PURGE_REASON)
      await page.getByTestId('open-purge-confirm-btn').click()
      await page.getByTestId('purge-confirm-slug-input').fill(tenantSlug)
      await page.getByTestId('confirm-purge-btn').click()
      await expect(page.getByTestId('backoffice-tenant-detail')).toContainText('purged', {
        timeout: 60_000,
      })

      await page.getByTestId('signup-default-tokens-input').fill(String(DEFAULT_STARTER_TOKENS))
      await page.getByTestId('signup-settings-reason-input').fill(E2E_RESTORE_STARTER_TOKENS_REASON)
      await page.getByTestId('save-signup-settings-btn').click()
      await expect(page.getByTestId('backoffice-status-banner')).toBeVisible({ timeout: 15_000 })
    } finally {
      await restoreDefaultStarterTokens(request)
    }
  })
})