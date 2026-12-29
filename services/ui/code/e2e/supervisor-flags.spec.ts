import { execFileSync } from 'node:child_process'
import path from 'node:path'

import { test, expect, type APIRequestContext, type Page } from '@playwright/test'

test.setTimeout(180_000)

const API_BASE = process.env.E2E_API_URL || 'http://localhost:8888'

type GraphNode = {
  id: string
  node_type: 'agent' | 'context'
  kind: string
  title: string
  slug?: string
  path?: string
  department?: string
}

type GraphEdge = { source: string; target: string }

type NodeFlagRow = {
  id: string
  concern: string
  addressed: boolean
  node_title?: string
}

function adminHeaders(): Record<string, string> {
  return { 'X-Tenant-Slug': 'dogfood', 'X-Dev-User-Id': 'dev-admin' }
}

async function fetchGraph(request: APIRequestContext): Promise<Record<string, unknown>> {
  const response = await request.get(`${API_BASE}/v1/graph`, { headers: adminHeaders() })
  expect(response.ok(), `GET /v1/graph failed: ${response.status()}`).toBeTruthy()
  return (await response.json()) as Record<string, unknown>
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
      'node_type' in row &&
      'title' in row &&
      typeof (row as GraphNode).title === 'string',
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

async function seedDogfoodReset(_request: APIRequestContext): Promise<void> {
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
  const body = JSON.parse(lines[lines.length - 1] ?? '{}') as { tenant_id?: string }
  expect(body.tenant_id).toBeTruthy()
}

async function assertAgentSupervisorZeroEdges(
  request: APIRequestContext,
): Promise<{ supervisorId: string }> {
  const graph = await fetchGraph(request)
  const supervisor = graphNodes(graph).find(
    (node) =>
      node.node_type === 'agent' &&
      (node.slug === 'agent-supervisor' || node.title === 'Agent Supervisor'),
  )
  expect(supervisor, 'Agent Supervisor must exist on the dogfood graph').toBeDefined()
  expect(supervisor!.department).toBe('operations')

  const touching = graphEdges(graph).filter(
    (edge) => edge.source === supervisor!.id || edge.target === supervisor!.id,
  )
  expect(touching, 'Agent Supervisor must have zero canvas edges').toHaveLength(0)
  return { supervisorId: supervisor!.id }
}

async function fetchOpenFlags(request: APIRequestContext): Promise<NodeFlagRow[]> {
  const response = await request.get(`${API_BASE}/v1/flags`, {
    headers: adminHeaders(),
    params: { addressed: 'false' },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  const body = (await response.json()) as { flags?: NodeFlagRow[] }
  return body.flags ?? []
}

function parseDisplayedInteger(text: string): number {
  const digits = text.replace(/[^\d]/g, '')
  return digits.length > 0 ? Number(digits) : 0
}

async function waitForOperationalMap(page: Page): Promise<void> {
  await page.goto('/')
  await page.locator('.react-flow__node').first().waitFor({ state: 'visible', timeout: 60_000 })
}

async function openRedFlagsView(page: Page): Promise<void> {
  await page.getByRole('button', { name: 'Red Flags' }).click()
  await expect(page.getByTestId('supervisor-status-card')).toBeVisible({ timeout: 30_000 })
}

function churnFlagCard(page: Page) {
  return page.getByTestId('red-flag-card').filter({ hasText: /\[Churn Risk\]|churn/i })
}

test.describe('Supervisor Red Flags', () => {
  test('supervisor-flags E2E suite', async ({ page, request }) => {
    await seedDogfoodReset(request)
    await assertAgentSupervisorZeroEdges(request)

    await waitForOperationalMap(page)
    await openRedFlagsView(page)

    const statusCard = page.getByTestId('supervisor-status-card')
    await expect(statusCard.getByText('Agent Supervisor', { exact: true })).toBeVisible()
    await expect(page.getByTestId('supervisor-total-tokens')).toBeVisible()
    await expect(page.getByTestId('supervisor-total-cost')).toBeVisible()
    await expect(page.getByTestId('red-flag-card').first()).toBeVisible()

    await page.getByTestId('supervisor-open-drawer-btn').click()
    await expect(page.locator('.react-flow__node').first()).toBeVisible()
    const supervisorDrawer = page.getByTestId('node-drawer-content')
    await expect(supervisorDrawer).toBeVisible()
    await expect(page.getByRole('dialog', { name: 'Agent Supervisor' })).toBeVisible()

    await page.getByTestId('node-drawer-actions-btn').click()
    await expect(page.getByRole('menuitem', { name: /^turn off$/i })).toBeVisible()
    await expect(page.getByRole('menuitem', { name: /delete node/i })).toHaveCount(0)
    await page.keyboard.press('Escape')

    await supervisorDrawer.getByRole('tab', { name: 'Connections' }).click()
    await expect(supervisorDrawer.getByText(/Omniscient Supervision/i)).toBeVisible()

    await supervisorDrawer.getByRole('tab', { name: 'Status' }).click()
    const drawerRunNow = supervisorDrawer.getByRole('button', { name: /^run now$/i })
    await expect(drawerRunNow).toBeVisible()
    await expect(drawerRunNow).toBeEnabled()

    await openRedFlagsView(page)

    const graph = await fetchGraph(request)
    const conversations = graphNodes(graph).find(
      (node) =>
        node.node_type === 'context' &&
        (node.path === 'raw/prospect-calls' ||
          node.title === 'Account & Prospect Conversations'),
    )
    expect(conversations, 'Account & Prospect Conversations collection must exist').toBeDefined()

    const churnTranscript =
      'Customer threatened to cancel their contract and evaluate competitor options.'
    const childResponse = await request.post(
      `${API_BASE}/v1/contexts/${conversations!.id}/children`,
      {
        headers: adminHeaders(),
        data: {
          title: `E2E churn call ${Date.now()}`,
          markdown: `# Prospect call\n\n${churnTranscript}`,
          change_summary: 'E2E supervisor churn-risk signal',
        },
      },
    )
    expect(childResponse.ok(), await childResponse.text()).toBeTruthy()

    const tokensLocator = page.getByTestId('supervisor-total-tokens')
    const initialTokens = parseDisplayedInteger((await tokensLocator.textContent()) ?? '')

    await page.getByTestId('supervisor-run-now-btn').click()

    await expect
      .poll(
        async () => parseDisplayedInteger((await tokensLocator.textContent()) ?? ''),
        { timeout: 120_000 },
      )
      .toBeGreaterThan(initialTokens)

    await expect
      .poll(
        async () => {
          const openFlags = await fetchOpenFlags(request)
          return openFlags.some((flag) => /\[Churn Risk\]|churn/i.test(flag.concern))
        },
        { timeout: 120_000 },
      )
      .toBe(true)

    await openRedFlagsView(page)
    await expect(page.getByTestId('flags-filter-open')).toBeVisible()
    const churnCard = churnFlagCard(page)
    await expect(churnCard.first()).toBeVisible({ timeout: 30_000 })

    const churnFlagRow = (await fetchOpenFlags(request)).find((flag) =>
      /\[Churn Risk\]|churn/i.test(flag.concern),
    )
    expect(churnFlagRow, 'Open churn-related supervisor flag must exist').toBeDefined()
    const flaggedNodeTitle = (churnFlagRow!.node_title ?? '').trim()
    const concernSnippet = churnFlagRow!.concern.slice(0, 60)
    const specificChurnCard = page
      .getByTestId('red-flag-card')
      .filter({ hasText: concernSnippet })

    await expect(specificChurnCard.first()).toBeVisible({ timeout: 30_000 })
    await specificChurnCard.first().getByTestId('flag-open-node-btn').click()
    await expect(page.locator('.react-flow__node').first()).toBeVisible()
    await expect(page.getByTestId('node-drawer-content')).toBeVisible()
    if (flaggedNodeTitle.length > 0) {
      await expect(page.getByRole('dialog', { name: flaggedNodeTitle })).toBeVisible({
        timeout: 30_000,
      })
    }

    await openRedFlagsView(page)
    await expect(specificChurnCard.first()).toBeVisible()
    await specificChurnCard.first().getByTestId('flag-toggle-addressed-btn').click()

    await expect(specificChurnCard).toHaveCount(0, { timeout: 30_000 })

    await page.getByTestId('flags-filter-addressed').click()
    await expect(specificChurnCard.first()).toBeVisible({ timeout: 30_000 })
  })
})