import { createHash, randomBytes } from 'node:crypto'

import {
  test,
  expect,
  type APIRequestContext,
  type Locator,
  type Page,
  type Route,
} from '@playwright/test'

test.setTimeout(120_000)

const API_BASE = process.env.E2E_API_URL || 'http://localhost:8888'
const E2E_NAME_PREFIX = 'E2E '
const UI_OAUTH_REDIRECT = 'http://localhost:3000/oauth/callback'

const NON_ADMIN_USER = 'e2e-alice'
const NON_ADMIN_GROUP = 'sales'

const E2E_KEY_PREFIX = 'E2E MCP Key '
const E2E_OAUTH_CLIENT_PREFIX = 'E2E Playwright MCP '

type AccessPolicyLevel = 'disabled' | 'read_only' | 'read_write'

function adminHeaders(): Record<string, string> {
  return { 'X-Tenant-Slug': 'dogfood', 'X-Dev-User-Id': 'dev-admin' }
}

function bearerHeaders(token: string): Record<string, string> {
  return { Authorization: `Bearer ${token}` }
}

function pkcePair(): { verifier: string; challenge: string } {
  const verifier = randomBytes(32).toString('base64url')
  const challenge = createHash('sha256').update(verifier).digest('base64url')
  return { verifier, challenge }
}

function parseQueryParam(url: string, key: string): string | null {
  const parsed = new URL(url)
  return parsed.searchParams.get(key)
}

async function fetchAccessPolicies(
  request: APIRequestContext,
): Promise<{ mcp_policy: AccessPolicyLevel; api_policy: AccessPolicyLevel }> {
  const res = await request.get(`${API_BASE}/v1/access/policies`, { headers: adminHeaders() })
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as { mcp_policy: AccessPolicyLevel; api_policy: AccessPolicyLevel }
}

async function patchAccessPolicies(
  request: APIRequestContext,
  patch: Partial<{ mcp_policy: AccessPolicyLevel; api_policy: AccessPolicyLevel }>,
): Promise<void> {
  const res = await request.patch(`${API_BASE}/v1/access/policies`, {
    headers: adminHeaders(),
    data: patch,
  })
  expect(res.ok(), await res.text()).toBeTruthy()
}

async function installDevIdentityRoute(
  page: Page,
  identity: { userId: string; groupSlug: string },
): Promise<void> {
  await page.route(`${API_BASE}/**`, async (route) => {
    const headers = {
      ...route.request().headers(),
      'X-Tenant-Slug': 'dogfood',
      'X-Dev-User-Id': identity.userId,
      'X-Dev-Group-Slug': identity.groupSlug,
    }
    await route.continue({ headers })
  })
}

async function injectChatDeterministicHeader(route: Route): Promise<void> {
  if (route.request().method() !== 'POST') {
    await route.continue()
    return
  }
  const headers = {
    ...route.request().headers(),
    'X-Chat-Deterministic': '1',
  }
  await route.continue({ headers })
}

async function installChatDeterministicRoute(page: Page): Promise<void> {
  await page.route('**/v1/chat/threads/*/messages', injectChatDeterministicHeader)
  await page.route('**/v1/chat/threads/*/turns', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    const pathname = new URL(route.request().url()).pathname
    if (!pathname.endsWith('/turns')) {
      await route.continue()
      return
    }
    await injectChatDeterministicHeader(route)
  })
}

async function waitForOperationalMap(page: Page): Promise<void> {
  await page.goto('/')
  await page.locator('.react-flow__node').first().waitFor({ state: 'visible', timeout: 60_000 })
}

async function openUsersAccess(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Users & Access' }).click()
  await expect(page.getByRole('heading', { name: 'Users & Access' })).toBeVisible()
}

function cardTitle(page: Page, title: string): Locator {
  return page.locator('[data-slot="card-title"]', { hasText: title })
}

function cardByTitle(page: Page, title: string): Locator {
  return cardTitle(page, title).locator('xpath=ancestor::*[@data-slot="card"][1]')
}

function chatSidebar(page: Page): Locator {
  return page.getByTestId('chat-sidebar')
}

async function openChatViaHeader(page: Page): Promise<void> {
  await page.getByTestId('chat-toggle-btn').click()
  await expect(chatSidebar(page)).toBeVisible()
}

async function openChatViaShortcut(page: Page): Promise<void> {
  await page.keyboard.press('Meta+j')
  await expect(chatSidebar(page)).toBeVisible()
}

async function closeChat(page: Page): Promise<void> {
  const sidebar = chatSidebar(page)
  if (await sidebar.isVisible()) {
    await sidebar.getByRole('button', { name: 'Close chat' }).click()
    await expect(sidebar).toBeHidden()
  }
}

async function sendChatMessage(page: Page, text: string): Promise<void> {
  const input = page.getByTestId('chat-input')
  await input.fill(text)
  await page.getByTestId('chat-send-btn').click()
}

async function waitForChatIdle(page: Page): Promise<void> {
  const input = page.getByTestId('chat-input')
  await expect(input).toBeEnabled({ timeout: 120_000 })
  await expect(page.getByTestId('chat-send-btn').locator('.animate-spin')).toHaveCount(0)
}

function rectanglesOverlap(
  a: { x: number; y: number; width: number; height: number },
  b: { x: number; y: number; width: number; height: number },
  tolerancePx = 1,
): boolean {
  const aRight = a.x + a.width
  const aBottom = a.y + a.height
  const bRight = b.x + b.width
  const bBottom = b.y + b.height
  return !(
    aRight <= b.x + tolerancePx ||
    bRight <= a.x + tolerancePx ||
    aBottom <= b.y + tolerancePx ||
    bBottom <= a.y + tolerancePx
  )
}

async function openFirstGraphNodeDrawer(page: Page): Promise<void> {
  const node = page.locator('.react-flow__node').first()
  await node.click()
  await expect(page.getByTestId('node-drawer-content')).toBeVisible()
}

async function registerOAuthClient(
  request: APIRequestContext,
  name: string,
): Promise<string> {
  const res = await request.post(`${API_BASE}/v1/oauth/register`, {
    data: {
      client_name: name,
      redirect_uris: [UI_OAUTH_REDIRECT],
    },
  })
  expect(res.status(), await res.text()).toBe(201)
  const body = (await res.json()) as { client_id: string }
  expect(body.client_id).toMatch(/^mcp_client_/)
  return body.client_id
}

async function exchangeOAuthCode(
  request: APIRequestContext,
  args: { clientId: string; code: string; verifier: string },
): Promise<{ access_token: string; grant_id: string }> {
  const res = await request.post(`${API_BASE}/v1/oauth/token`, {
    data: {
      grant_type: 'authorization_code',
      code: args.code,
      client_id: args.clientId,
      redirect_uri: UI_OAUTH_REDIRECT,
      code_verifier: args.verifier,
    },
  })
  expect(res.ok(), await res.text()).toBeTruthy()
  const body = (await res.json()) as { access_token: string; grant_id: string }
  expect(body.access_token).toMatch(/^aiorg_mcp_/)
  return body
}

async function mcpPing(request: APIRequestContext, accessToken: string): Promise<void> {
  const res = await request.post(`${API_BASE}/mcp`, {
    headers: {
      ...bearerHeaders(accessToken),
      'Content-Type': 'application/json',
    },
    data: { jsonrpc: '2.0', id: 1, method: 'ping' },
  })
  expect(res.ok(), await res.text()).toBeTruthy()
  const body = (await res.json()) as { result?: unknown }
  expect(body.result).toBeDefined()
}

async function deleteChatThread(request: APIRequestContext, threadId: string): Promise<void> {
  await request.delete(`${API_BASE}/v1/chat/threads/${threadId}`, { headers: adminHeaders() })
}

async function deleteApiKey(request: APIRequestContext, keyId: string): Promise<void> {
  await request.delete(`${API_BASE}/v1/access/api-keys/${keyId}`, { headers: adminHeaders() })
}

async function revokeMcpGrant(request: APIRequestContext, grantId: string): Promise<void> {
  await request.delete(`${API_BASE}/v1/access/mcp/grants/${grantId}`, { headers: adminHeaders() })
}

async function cleanupE2ENodes(request: APIRequestContext): Promise<void> {
  const graphRes = await request.get(`${API_BASE}/v1/graph`, { headers: adminHeaders() })
  if (!graphRes.ok()) return
  const graph = (await graphRes.json()) as {
    nodes?: Array<{ id: string; node_type: string; title: string }>
  }
  for (const node of graph.nodes ?? []) {
    if (!node.title.startsWith(E2E_NAME_PREFIX)) continue
    if (node.node_type === 'agent') {
      await request.delete(`${API_BASE}/v1/agents/${node.id}`, { headers: adminHeaders() })
    } else if (node.node_type === 'context') {
      await request.delete(`${API_BASE}/v1/contexts/${node.id}`, { headers: adminHeaders() })
    }
  }
}

async function cleanupDeterministicGraphMutations(request: APIRequestContext): Promise<void> {
  const graphRes = await request.get(`${API_BASE}/v1/graph`, { headers: adminHeaders() })
  if (!graphRes.ok()) return
  const graph = (await graphRes.json()) as {
    nodes?: Array<{ id: string; node_type: string; title: string }>
  }
  for (const node of graph.nodes ?? []) {
    if (node.title === 'Pipeline Dashboard Agent' && node.node_type === 'agent') {
      await request.delete(`${API_BASE}/v1/agents/${node.id}`, { headers: adminHeaders() })
    }
    if (node.title === 'Customer Accounts' && node.node_type === 'context') {
      await request.delete(`${API_BASE}/v1/contexts/${node.id}`, { headers: adminHeaders() })
    }
  }
}

async function cleanupE2EApiKeys(request: APIRequestContext): Promise<void> {
  const res = await request.get(`${API_BASE}/v1/access/api-keys`, {
    headers: adminHeaders(),
    params: { scope: 'all' },
  })
  if (!res.ok()) return
  const keys = ((await res.json()) as { api_keys: Array<{ id: string; name: string }> }).api_keys
  for (const key of keys) {
    if (key.name.startsWith(E2E_KEY_PREFIX)) {
      await deleteApiKey(request, key.id)
    }
  }
}

test.describe('Users & Access — tenant admin', () => {
  test('shows Groups & Permissions, MCP Access, and API & Docs including OpenAPI explorer', async ({
    page,
  }) => {
    await waitForOperationalMap(page)
    await openUsersAccess(page)

    await expect(page.getByRole('tab', { name: 'Groups & Permissions' })).toBeVisible()
    await expect(page.getByRole('tab', { name: 'MCP Access' })).toBeVisible()
    await expect(page.getByRole('tab', { name: 'API & Docs' })).toBeVisible()

    await expect(page.getByRole('button', { name: 'New Group' })).toBeVisible()
    await expect(
      cardByTitle(page, 'Auth0 SSO & current identity').getByText('Tenant Admin', { exact: true }),
    ).toBeVisible()
    await expect(page.getByRole('heading', { name: 'RBAC groups' })).toBeVisible()

    await page.getByRole('tab', { name: 'MCP Access' }).click()
    await expect(cardTitle(page, 'Connect MCP clients')).toBeVisible()
    await expect(page.getByLabel('MCP server URL')).toHaveValue(`${API_BASE}/mcp`)
    await expect(cardTitle(page, 'Tenant MCP policy')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Read & Write' }).first()).toBeVisible()
    await expect(cardTitle(page, 'My OAuth grants')).toBeVisible()
    await expect(cardTitle(page, 'Organization OAuth grants')).toBeVisible()

    await page.getByRole('tab', { name: 'API & Docs' }).click()
    await expect(cardTitle(page, 'Tenant API policy')).toBeVisible()
    await expect(cardTitle(page, 'Personal API keys')).toBeVisible()
    await expect(cardTitle(page, 'Organization API keys')).toBeVisible()
    await expect(cardTitle(page, 'Interactive OpenAPI explorer')).toBeVisible()
    await expect(page.getByRole('link', { name: 'Open Swagger UI' })).toBeVisible()

    const filter = page.getByPlaceholder('Filter by path, method, summary, or tag')
    await filter.fill('/healthz')
    const healthEndpoint = page.locator('.font-mono', { hasText: '/healthz' }).first()
    await expect(healthEndpoint).toBeVisible()
    await healthEndpoint.click()
    await page.getByRole('button', { name: 'Try it' }).click()
    await expect(page.getByText('HTTP 200')).toBeVisible({ timeout: 30_000 })
  })
})

test.describe('Users & Access — non-admin via dev headers', () => {
  test('covers all tabs without calling GET /v1/rbac/groups', async ({ page }) => {
    const rbacGroupGets: Array<{ status: number }> = []
    await installDevIdentityRoute(page, {
      userId: NON_ADMIN_USER,
      groupSlug: NON_ADMIN_GROUP,
    })
    await page.route('**/v1/rbac/groups', async (route) => {
      if (route.request().method() === 'GET') {
        const response = await route.fetch()
        rbacGroupGets.push({ status: response.status() })
        await route.fulfill({ response })
        return
      }
      await route.continue()
    })

    await waitForOperationalMap(page)
    await openUsersAccess(page)

    await expect(page.getByText('Standard member')).toBeVisible()
    await expect(cardTitle(page, 'My Access')).toBeVisible()
    await expect(page.getByRole('button', { name: 'New Group' })).toHaveCount(0)
    await expect(page.getByRole('heading', { name: 'RBAC groups' })).toHaveCount(0)

    await page.getByRole('tab', { name: 'MCP Access' }).click()
    await expect(cardTitle(page, 'My OAuth grants')).toBeVisible()
    await expect(cardTitle(page, 'Organization OAuth grants')).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Read & Write' })).toHaveCount(0)

    await page.getByRole('tab', { name: 'API & Docs' }).click()
    await expect(cardTitle(page, 'Personal API keys')).toBeVisible()
    await expect(cardTitle(page, 'Organization API keys')).toHaveCount(0)
    await expect(cardTitle(page, 'Interactive OpenAPI explorer')).toBeVisible()

    await page.waitForTimeout(500)
    expect(rbacGroupGets.length).toBe(0)
    expect(rbacGroupGets.filter((r) => r.status === 403).length).toBe(0)
  })
})

test.describe('OAuth 2.1 consent & external MCP client', () => {
  let originalPolicies: { mcp_policy: AccessPolicyLevel; api_policy: AccessPolicyLevel }
  const grantIds: string[] = []

  test.beforeAll(async ({ request }) => {
    originalPolicies = await fetchAccessPolicies(request)
    await patchAccessPolicies(request, { mcp_policy: 'read_write', api_policy: 'read_write' })
  })

  test.afterAll(async ({ request }) => {
    for (const grantId of grantIds) {
      await revokeMcpGrant(request, grantId)
    }
    await patchAccessPolicies(request, {
      mcp_policy: originalPolicies.mcp_policy,
      api_policy: originalPolicies.api_policy,
    })
  })

  test('consent dialog, token exchange, /mcp ping, grant list + revoke in MCP Access', async ({
    page,
    request,
  }) => {
    const clientName = `${E2E_OAUTH_CLIENT_PREFIX}${Date.now()}`
    const clientId = await registerOAuthClient(request, clientName)
    const { verifier, challenge } = pkcePair()
    const state = `e2e-oauth-${Date.now()}`

    const authorizeUrl = new URL('http://localhost:3000/')
    authorizeUrl.searchParams.set('oauth_authorize', '1')
    authorizeUrl.searchParams.set('client_id', clientId)
    authorizeUrl.searchParams.set('redirect_uri', UI_OAUTH_REDIRECT)
    authorizeUrl.searchParams.set('response_type', 'code')
    authorizeUrl.searchParams.set('code_challenge', challenge)
    authorizeUrl.searchParams.set('code_challenge_method', 'S256')
    authorizeUrl.searchParams.set('scope', 'read_write')
    authorizeUrl.searchParams.set('state', state)
    authorizeUrl.searchParams.set('no_redirect', '1')

    await page.goto(authorizeUrl.pathname + authorizeUrl.search)

    const dialog = page.getByRole('dialog', { name: 'Authorize MCP access' })
    await expect(dialog).toBeVisible({ timeout: 60_000 })
    await expect(dialog.getByText(clientName)).toBeVisible()

    await dialog.getByRole('button', { name: 'Approve Access' }).click()
    await expect(dialog.getByText('Authorization approved')).toBeVisible({ timeout: 30_000 })

    const continueLink = dialog.getByRole('link', { name: 'Continue to application' })
    const redirectHref = await continueLink.getAttribute('href')
    expect(redirectHref).toBeTruthy()
    const code = parseQueryParam(redirectHref!, 'code')
    expect(code).toBeTruthy()

    const tokens = await exchangeOAuthCode(request, { clientId, code: code!, verifier })
    grantIds.push(tokens.grant_id)
    await mcpPing(request, tokens.access_token)

    await dialog.getByRole('button', { name: 'Close' }).click()
    await expect(dialog).toBeHidden()

    await openUsersAccess(page)
    await page.getByRole('tab', { name: 'MCP Access' }).click()
    const grantCard = page
      .locator('main')
      .getByText(clientName)
      .locator('xpath=ancestor::div[contains(@class,"rounded-lg")][1]')
    await expect(grantCard).toBeVisible()
    await grantCard.getByRole('button', { name: 'Revoke' }).click()
    await expect(grantCard.getByText('Revoked')).toBeVisible({ timeout: 15_000 })
    grantIds.length = 0
  })
})

test.describe('Personal API keys & external REST client', () => {
  let originalPolicies: { mcp_policy: AccessPolicyLevel; api_policy: AccessPolicyLevel }
  const createdKeyIds: string[] = []

  test.beforeAll(async ({ request }) => {
    originalPolicies = await fetchAccessPolicies(request)
    await patchAccessPolicies(request, { mcp_policy: 'read_write', api_policy: 'read_write' })
  })

  test.afterAll(async ({ request }) => {
    for (const keyId of createdKeyIds) {
      await deleteApiKey(request, keyId)
    }
    await cleanupE2EApiKeys(request)
    await patchAccessPolicies(request, {
      mcp_policy: originalPolicies.mcp_policy,
      api_policy: originalPolicies.api_policy,
    })
  })

  test('create key in UI, one-time reveal, read_only GET 200 / POST 403, revoke', async ({
    page,
    request,
  }) => {
    await waitForOperationalMap(page)
    await openUsersAccess(page)
    await page.getByRole('tab', { name: 'API & Docs' }).click()

    const keyName = `${E2E_KEY_PREFIX}${Date.now()}`
    await page.getByLabel('Name', { exact: true }).fill(keyName)
    await page.locator('#api-key-scope').selectOption('read_only')
    await page.getByRole('button', { name: 'Create API Key', exact: true }).click()

    await expect(page.getByText('Copy your new API key now')).toBeVisible()
    const tokenInput = page.locator('input.font-mono').first()
    const pat = await tokenInput.inputValue()
    expect(pat).toMatch(/^aiorg_pat_/)

    const listedRes = await request.get(`${API_BASE}/v1/access/api-keys`, {
      headers: adminHeaders(),
      params: { scope: 'all' },
    })
    const listed = (await listedRes.json()) as { api_keys: Array<{ id: string; name: string }> }
    const created = listed.api_keys.find((k) => k.name === keyName)
    expect(created).toBeTruthy()
    createdKeyIds.push(created!.id)

    const graph = await request.get(`${API_BASE}/v1/graph`, { headers: bearerHeaders(pat) })
    expect(graph.status()).toBe(200)

    const agentsRes = await request.get(`${API_BASE}/v1/graph`, { headers: adminHeaders() })
    const agentsBody = (await agentsRes.json()) as {
      nodes?: Array<{ id: string; node_type: string }>
    }
    const agentNode = (agentsBody.nodes ?? []).find((n) => n.node_type === 'agent')
    expect(agentNode).toBeTruthy()

    const writeBlocked = await request.post(`${API_BASE}/v1/flags`, {
      headers: bearerHeaders(pat),
      data: { agent_id: agentNode!.id, concern: 'E2E read_only PAT must not write' },
    })
    expect(writeBlocked.status()).toBe(403)

    await page.getByRole('button', { name: 'Dismiss' }).click()
    await expect(page.getByText('Copy your new API key now')).toHaveCount(0)

    const row = cardByTitle(page, 'Personal API keys').locator('tr', { hasText: keyName })
    await row.getByRole('button', { name: 'Revoke' }).click()
    await expect(row.getByText('Revoked')).toBeVisible({ timeout: 15_000 })

    const revokedGet = await request.get(`${API_BASE}/v1/graph`, { headers: bearerHeaders(pat) })
    expect(revokedGet.status()).toBe(401)
  })
})

test.describe('Docked chat sidebar & NodeDrawer coexistence', () => {
  test.setTimeout(180_000)

  let originalPolicies: { mcp_policy: AccessPolicyLevel; api_policy: AccessPolicyLevel }
  const threadIds: string[] = []

  test.beforeAll(async ({ request }) => {
    originalPolicies = await fetchAccessPolicies(request)
    await patchAccessPolicies(request, { mcp_policy: 'read_write', api_policy: 'read_write' })
  })

  test.afterAll(async ({ request }) => {
    for (const threadId of threadIds) {
      await deleteChatThread(request, threadId)
    }
    await cleanupDeterministicGraphMutations(request)
    await cleanupE2ENodes(request)
    await patchAccessPolicies(request, {
      mcp_policy: originalPolicies.mcp_policy,
      api_policy: originalPolicies.api_policy,
    })
  })

  test.beforeEach(async ({ page }) => {
    await installChatDeterministicRoute(page)
  })

  test('⌘J / header toggle, non-overlapping panels, thinking collapse, SME force commit, saturation, @-reference', async ({
    page,
    request,
  }) => {
    await waitForOperationalMap(page)
    await openFirstGraphNodeDrawer(page)

    await openChatViaHeader(page)
    await closeChat(page)
    await openChatViaShortcut(page)

    const drawer = page.getByTestId('node-drawer-content')
    const sidebar = chatSidebar(page)
    await expect
      .poll(async () => {
        const [drawerBox, sidebarBox] = await Promise.all([
          drawer.boundingBox(),
          sidebar.boundingBox(),
        ])
        if (!drawerBox || !sidebarBox) return false
        return !rectanglesOverlap(drawerBox, sidebarBox)
      })
      .toBe(true)

    const drawerTitle = drawer.getByRole('textbox').first()
    await drawerTitle.click()
    await drawerTitle.fill('E2E drawer typing')
    await expect(drawerTitle).toHaveValue('E2E drawer typing')

    const chatInput = page.getByTestId('chat-input')
    await chatInput.click()
    await chatInput.fill('E2E chat typing probe')
    await expect(chatInput).toHaveValue('E2E chat typing probe')

    await sendChatMessage(page, 'Show me the org graph')
    await waitForChatIdle(page)
    const assistantThinking = sidebar.locator('[data-state="closed"] button').first()
    await expect(assistantThinking).toBeVisible()
    await expect(sidebar.getByText(/get_org_graph|Graph|org/i).first()).toBeVisible()

    await sendChatMessage(
      page,
      'Create a Pipeline Dashboard Agent for sales forecasting',
    )
    await waitForChatIdle(page)
    const forceBtn = sidebar.getByRole('button', { name: 'Commit Anyway (Force)' })
    await expect(forceBtn).toBeVisible()
    await expect(sidebar.getByText('worried').first()).toBeVisible()
    await forceBtn.click()
    await expect(sidebar.getByText('Committed').first()).toBeVisible({ timeout: 60_000 })
    await expect(page.getByText('Pipeline Dashboard Agent').first()).toBeVisible({ timeout: 60_000 })

    await expect(drawerTitle).toHaveValue('Pipeline Dashboard Agent', { timeout: 15_000 })
    await drawerTitle.fill('E2E drawer still live')
    await expect(drawerTitle).toHaveValue('E2E drawer still live')

    const threadListRes = await request.get(`${API_BASE}/v1/chat/threads`, {
      headers: adminHeaders(),
    })
    const threads = ((
      await threadListRes.json()) as { threads: Array<{ id: string; title?: string }> }
    ).threads
    const activeThread = threads[0]
    expect(activeThread?.id).toBeTruthy()
    threadIds.push(activeThread.id)

    const newThreadCreated = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        new URL(res.url()).pathname.endsWith('/v1/chat/threads') &&
        res.status() === 201,
    )
    await sidebar.getByRole('button', { name: 'New chat' }).click()
    await newThreadCreated

    await sendChatMessage(page, 'Thread B seed message for history')
    await waitForChatIdle(page)

    const threadsAfterB = ((
      await (
        await request.get(`${API_BASE}/v1/chat/threads`, { headers: adminHeaders() })
      ).json()
    ) as { threads: Array<{ id: string; title?: string }> }).threads
    for (const row of threadsAfterB.slice(0, 3)) {
      if (!threadIds.includes(row.id)) threadIds.push(row.id)
    }

    await sidebar.getByRole('button', { name: 'Reference chat' }).click()
    const refMenuItem = page
      .getByRole('menuitem')
      .filter({ hasNotText: 'No other threads' })
      .first()
    await expect(refMenuItem).toBeVisible()
    await refMenuItem.click()
    await expect(sidebar.getByText(/^@/)).toBeVisible()

    await sendChatMessage(page, 'Summarize the referenced thread context')
    await waitForChatIdle(page)
    await expect(sidebar.getByText(/References:/i)).toBeVisible()

    await sendChatMessage(page, 'simulate saturation in this chat session')
    await waitForChatIdle(page)
    await expect(page.getByTestId('chat-saturation-warning')).toBeVisible()
    await expect(sidebar.getByText(/Context: (8\d|9\d|100)%/)).toBeVisible()

    await sidebar.getByRole('button', { name: 'Start New Chat' }).click()
    await expect(page.getByTestId('chat-saturation-warning')).toHaveCount(0)
    await expect(
      page.getByText('Ask about your org, request changes, or explore CRM and reports.'),
    ).toBeVisible()
    await expect(sidebar.getByText(/^@/)).toBeVisible()
  })

  test('async POST /turns renders worker reply; Stop posts /cancel and returns idle', async ({
    page,
  }) => {
    let holdEventsPoll = true

    await page.route('**/v1/chat/threads/*/turns/*/events*', async (route) => {
      if (holdEventsPoll) {
        await expect
          .poll(() => holdEventsPoll, { timeout: 120_000 })
          .toBe(false)
      }
      await route.continue()
    })

    await waitForOperationalMap(page)
    await openChatViaShortcut(page)
    const sidebar = chatSidebar(page)

    const turnStarted = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        res.url().includes('/v1/chat/threads/') &&
        new URL(res.url()).pathname.endsWith('/turns') &&
        res.status() === 202,
    )

    void sendChatMessage(page, 'Show me the org graph')
    await turnStarted

    const stopBtn = page.getByTestId('chat-stop-btn')
    await expect(stopBtn).toBeVisible({ timeout: 30_000 })

    const cancelPosted = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        res.url().includes('/cancel') &&
        res.status() === 200,
    )

    await stopBtn.click()
    await cancelPosted

    holdEventsPoll = false

    await expect(stopBtn).toBeHidden({ timeout: 30_000 })
    await expect(page.getByTestId('chat-send-btn')).toBeVisible()
    await expect(page.getByTestId('chat-error')).toHaveCount(0)
    await waitForChatIdle(page)

    await sendChatMessage(page, 'Show me the org graph')
    await waitForChatIdle(page)
    await expect(sidebar.getByText(/get_org_graph|Graph|org/i).first()).toBeVisible({
      timeout: 60_000,
    })
    await expect(page.getByTestId('chat-error')).toHaveCount(0)
  })
})