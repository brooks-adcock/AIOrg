import { test, expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'

const API_BASE = process.env.E2E_API_URL || 'http://localhost:8888'
export const E2E_NAME_PREFIX = 'E2E '

const CANONICAL_PROVIDERS = [
  'Salesforce',
  'Zendesk',
  'Gong',
  'Jira',
  'Notion',
  'GitHub',
  'Cursor',
  'Zoom',
] as const

const STARTER_PULL_PUSH_NAMES = [
  'Gong Pull',
  'Zoom Pull',
  'Salesforce Pull',
  'Zendesk Pull',
  'Jira Push',
  'Notion Push',
  'Zendesk Push',
  'Salesforce Account Push',
  'Salesforce Opportunity Push',
] as const

const RETIRED_STARTER_NAMES = [
  'Gong Sync',
  'Zoom Sync',
  'Salesforce Sync',
  'Zendesk Sync',
  'Jira Updater',
  'Notion Updater',
] as const

const DRIFTED_SECRET_PROVIDERS = ['Analytics', 'Vercel', 'AWS', 'Claude Code'] as const

type GraphNode = {
  id: string
  node_type: 'agent' | 'context'
  kind: string
  title: string
  slug?: string
  path?: string
  connector_type?: string
}

type GraphEdge = { source: string; target: string }

async function fetchGraph(request: APIRequestContext): Promise<Record<string, unknown>> {
  const response = await request.get(`${API_BASE}/v1/graph`)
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

/** Deletes agents/contexts created during tests (titles starting with {@link E2E_NAME_PREFIX}). */
export async function cleanupE2ENodes(request: APIRequestContext): Promise<void> {
  const graph = await fetchGraph(request)
  for (const node of graphNodes(graph)) {
    if (!node.title.startsWith(E2E_NAME_PREFIX)) continue
    if (node.node_type === 'agent') {
      await request.delete(`${API_BASE}/v1/agents/${node.id}`)
    } else if (node.node_type === 'context') {
      await request.delete(`${API_BASE}/v1/contexts/${node.id}`)
    }
  }
}

function newE2EName(label: string): string {
  return `${E2E_NAME_PREFIX}${label} ${Date.now()}`
}

function wizardDialog(page: Page): Locator {
  return page.getByRole('dialog', { name: 'New node' })
}

async function waitForOperationalMap(page: Page): Promise<void> {
  await page.goto('/')
  await page.locator('.react-flow__node').first().waitFor({ state: 'visible', timeout: 30_000 })
}

async function openCanvasContextMenu(page: Page): Promise<void> {
  const pane = page.locator('.react-flow__pane').first()
  await pane.waitFor({ state: 'visible' })
  const box = await pane.boundingBox()
  if (!box) {
    throw new Error('Operational Map canvas pane has no bounding box')
  }
  await pane.click({
    button: 'right',
    position: { x: Math.max(8, box.width * 0.45), y: Math.max(8, box.height * 0.55) },
  })
}

async function openNewNodeWizard(page: Page): Promise<Locator> {
  await openCanvasContextMenu(page)
  await page.getByRole('menuitem', { name: 'New node' }).click()
  const dialog = wizardDialog(page)
  await expect(dialog).toBeVisible()
  return dialog
}

async function clickContinueIfVisible(dialog: Locator): Promise<void> {
  const continueBtn = dialog.getByRole('button', { name: /^continue$/i })
  if (await continueBtn.isVisible()) {
    await continueBtn.click()
  }
}

async function advanceUntilDepartmentVisible(dialog: Locator): Promise<void> {
  const department = dialog.getByLabel('Department')
  for (let step = 0; step < 6; step += 1) {
    if (await department.isVisible()) return
    await clickContinueIfVisible(dialog)
  }
  await expect(department).toBeVisible()
}

async function clickFirstNonBlankTemplateCard(dialog: Locator): Promise<void> {
  const template = dialog
    .getByRole('button')
    .filter({ hasNotText: /^(back|close|blank)/i })
    .first()
  await expect(template).toBeVisible()
  await template.click()
}

async function expectWizardHidesSlugAndPath(dialog: Locator): Promise<void> {
  await expect(dialog.getByLabel(/^slug$/i)).toHaveCount(0)
  await expect(dialog.getByLabel(/^path$/i)).toHaveCount(0)
  await expect(dialog.getByPlaceholder(/slug/i)).toHaveCount(0)
  await expect(dialog.getByPlaceholder(/path/i)).toHaveCount(0)
}

async function fillLabeledField(dialog: Locator, label: string | RegExp, value: string): Promise<void> {
  await dialog.getByLabel(label).fill(value)
}

async function clickWizardPrimaryCreate(dialog: Locator): Promise<void> {
  await dialog.getByRole('button', { name: /^create$/i }).click()
}

async function expectNodeDrawerOpen(page: Page, nodeLabel: string): Promise<void> {
  await expect(wizardDialog(page)).toHaveCount(0)
  await expect(page.locator('[data-slot="sheet-content"]')).toBeVisible()
  await expect(page.getByRole('dialog', { name: nodeLabel })).toBeVisible()
}

async function closeNodeDrawer(page: Page): Promise<void> {
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-slot="sheet-content"]')).toHaveCount(0)
}

test.describe('Node Creation Wizard', () => {
  test.afterEach(async ({ request }) => {
    await cleanupE2ENodes(request)
  })

  test('starter graph uses Push/Pull names and Connection Secrets lists the 8 canonical providers', async ({
    page,
  }) => {
    await waitForOperationalMap(page)

    for (const name of STARTER_PULL_PUSH_NAMES) {
      await expect(page.getByText(name, { exact: true }).first()).toBeVisible()
    }
    for (const retired of RETIRED_STARTER_NAMES) {
      await expect(page.getByText(retired, { exact: true })).toHaveCount(0)
    }

    await page.getByRole('button', { name: 'Connection Secrets' }).click()
    await page.getByRole('button', { name: /add secret/i }).click()

    const providerSelect = page.getByLabel(/^provider$/i)
    await expect(providerSelect).toBeVisible()
    const optionLabels = await providerSelect.locator('option').allTextContents()

    for (const provider of CANONICAL_PROVIDERS) {
      expect(
        optionLabels.some((label) => label.trim() === provider || label.includes(provider)),
        `Expected provider option "${provider}" in ${JSON.stringify(optionLabels)}`,
      ).toBe(true)
    }
    for (const drifted of DRIFTED_SECRET_PROVIDERS) {
      expect(
        optionLabels.some((label) => label.includes(drifted)),
        `Drifted provider "${drifted}" must not appear in provider options`,
      ).toBe(false)
    }
  })

  test('wizard Step 1 shows Agent, Context, and Connector categories; hides slug/path; pre-fills Department', async ({
    page,
  }) => {
    await waitForOperationalMap(page)
    const dialog = await openNewNodeWizard(page)

    await expect(dialog.getByRole('heading', { name: 'Agent' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /^basic agent\b/i })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /^specialist agent\b/i })).toBeVisible()

    await expect(dialog.getByRole('heading', { name: 'Context' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /^guidance\b/i })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /^document\b/i })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /^collection\b/i })).toBeVisible()

    await expect(dialog.getByRole('heading', { name: 'Connector' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /^connector\b/i })).toBeVisible()

    await dialog.getByRole('button', { name: /^basic agent\b/i }).click()
    await dialog.getByRole('button', { name: /^blank\b/i }).click()
    await advanceUntilDepartmentVisible(dialog)

    const department = dialog.getByLabel('Department')
    await expect(department).toBeVisible()
    const departmentValue = await department.inputValue()
    expect(departmentValue.length).toBeGreaterThan(0)

    await expectWizardHidesSlugAndPath(dialog)
  })

  test('create Basic Agent from template and Blank auto-opens NodeDrawer', async ({ page }) => {
    await waitForOperationalMap(page)

    const fromTemplate = newE2EName('Basic Agent template')
    let dialog = await openNewNodeWizard(page)
    await dialog.getByRole('button', { name: /^basic agent\b/i }).click()
    const blankBtn = dialog.getByRole('button', { name: /^blank\b/i })
    await expect(blankBtn).toBeVisible()
    const firstTemplate = dialog
      .getByRole('button')
      .filter({ hasNotText: /^(back|close|blank)/i })
      .first()
    await expect(firstTemplate).toBeVisible()
    const [tplBox, blankBox] = await Promise.all([
      firstTemplate.boundingBox(),
      blankBtn.boundingBox(),
    ])
    expect(tplBox && blankBox && tplBox.y <= blankBox.y).toBe(true)
    await firstTemplate.click()
    await advanceUntilDepartmentVisible(dialog)
    await fillLabeledField(dialog, /^name$/i, fromTemplate)
    await clickWizardPrimaryCreate(dialog)
    await expectNodeDrawerOpen(page, fromTemplate)
    await closeNodeDrawer(page)

    const fromBlank = newE2EName('Basic Agent blank')
    dialog = await openNewNodeWizard(page)
    await dialog.getByRole('button', { name: /^basic agent\b/i }).click()
    await dialog.getByRole('button', { name: /^blank\b/i }).click()
    await advanceUntilDepartmentVisible(dialog)
    await fillLabeledField(dialog, /^name$/i, fromBlank)
    await clickWizardPrimaryCreate(dialog)
    await expectNodeDrawerOpen(page, fromBlank)
  })

  test('create Specialist Agent shows only Tavus Conversation (never Agent Supervisor) and opens Tavus drawer', async ({
    page,
  }) => {
    await waitForOperationalMap(page)
    const dialog = await openNewNodeWizard(page)
    await dialog.getByRole('button', { name: /^specialist agent\b/i }).click()

    await expect(dialog.getByRole('button', { name: /^tavus conversation\b/i })).toBeVisible()
    await expect(dialog.getByText('Agent Supervisor')).toHaveCount(0)

    await dialog.getByRole('button', { name: /^tavus conversation\b/i }).click()
    const tavusBlank = dialog.getByRole('button', { name: /^blank\b/i })
    await expect(tavusBlank).toBeVisible()
    const firstPreset = dialog.getByRole('button', { name: /tavus/i }).first()
    await expect(firstPreset).toBeVisible()
    const [presetBox, blankBtnBox] = await Promise.all([
      firstPreset.boundingBox(),
      tavusBlank.boundingBox(),
    ])
    expect(presetBox && blankBtnBox && presetBox.x < blankBtnBox.x).toBe(true)
    await tavusBlank.click()

    const tavusName = newE2EName('Tavus Specialist')
    await advanceUntilDepartmentVisible(dialog)
    await fillLabeledField(dialog, /^name$/i, tavusName)
    await clickWizardPrimaryCreate(dialog)
    await expectNodeDrawerOpen(page, tavusName)
    await expect(page.getByRole('dialog', { name: tavusName })).toContainText(/tavus/i)
  })

  test('create Context (Guidance, Document, Collection) from template and Blank opens Context drawer', async ({
    page,
  }) => {
    await waitForOperationalMap(page)

    for (const kind of ['Guidance', 'Document', 'Collection'] as const) {
      const kindPrefix = new RegExp(`^${kind}\\b`, 'i')

      const fromTemplate = newE2EName(`${kind} template`)
      let dialog = await openNewNodeWizard(page)
      await dialog.getByRole('button', { name: kindPrefix }).click()
      await expect(dialog.getByRole('button', { name: /^blank\b/i })).toBeVisible()
      await clickFirstNonBlankTemplateCard(dialog)
      await advanceUntilDepartmentVisible(dialog)
      await fillLabeledField(dialog, /^title$/i, fromTemplate)
      await clickWizardPrimaryCreate(dialog)
      await expectNodeDrawerOpen(page, fromTemplate)
      await closeNodeDrawer(page)

      const fromBlank = newE2EName(`${kind} blank`)
      dialog = await openNewNodeWizard(page)
      await dialog.getByRole('button', { name: kindPrefix }).click()
      await dialog.getByRole('button', { name: /^blank\b/i }).click()
      await advanceUntilDepartmentVisible(dialog)
      await fillLabeledField(dialog, /^title$/i, fromBlank)
      await clickWizardPrimaryCreate(dialog)
      await expectNodeDrawerOpen(page, fromBlank)
      await closeNodeDrawer(page)
    }
  })

  test('create Specialist Connector (Gong Pull) unbound forces Off with warning in wizard and auto-opened drawer', async ({
    page,
    request,
  }) => {
    await waitForOperationalMap(page)
    const connectorName = newE2EName('Gong Pull')

    try {
      const dialog = await openNewNodeWizard(page)
      await dialog.getByRole('button', { name: /^connector\b/i }).click()

      await dialog.getByPlaceholder('Search connectors').fill('Gong')
      await dialog.getByRole('button', { name: /^gong\b/i }).click()

      const pullBtn = dialog.getByRole('button', { name: /^pull\b/i })
      if (await pullBtn.isVisible()) {
        await pullBtn.click()
      }
      await clickContinueIfVisible(dialog)

      await advanceUntilDepartmentVisible(dialog)
      await fillLabeledField(dialog, /^connector name$/i, connectorName)
      await expect(
        dialog.getByText(/connection secret|bind a secret|unbound|will be created off|disabled/i).first(),
      ).toBeVisible()

      await clickWizardPrimaryCreate(dialog)
      await expectNodeDrawerOpen(page, connectorName)

      const drawer = page.getByRole('dialog', { name: connectorName })
      await expect(drawer.getByRole('button', { name: /^turn on$/i })).toBeDisabled()
      await expect(
        drawer.getByText(/connection secret|bind a secret|unbound|off|disabled/i).first(),
      ).toBeVisible()

      const graph = await fetchGraph(request)
      const created = graphNodes(graph).find((n) => n.title === connectorName && n.node_type === 'agent')
      expect(created).toBeDefined()
      expect(created!.kind).toBe('connector')

      const detail = await request.get(`${API_BASE}/v1/agents/${created!.id}`)
      expect(detail.ok()).toBeTruthy()
      const body = (await detail.json()) as { is_enabled?: boolean }
      expect(body.is_enabled).toBe(false)
    } finally {
      await cleanupE2ENodes(request)
    }
  })

  test('create MCP Connector pair (Jira Push) creates two wired nodes and auto-opens drawer', async ({
    page,
    request,
  }) => {
    await waitForOperationalMap(page)
    const connectorName = newE2EName('Jira Push connector')
    const pairedAgentName = newE2EName('Jira Push paired agent')

    try {
      const dialog = await openNewNodeWizard(page)
      await dialog.getByRole('button', { name: /^connector\b/i }).click()

      await dialog.getByPlaceholder('Search connectors').fill('Jira')
      await dialog.getByRole('button', { name: /^jira\b/i }).click()

      await dialog.getByRole('button', { name: /^push\b/i }).click()

      await expect(dialog.getByRole('button', { name: /^blank agent\b/i })).toBeVisible()
      await dialog.getByRole('button', { name: /^blank agent\b/i }).click()
      await clickContinueIfVisible(dialog)

      await advanceUntilDepartmentVisible(dialog)
      await fillLabeledField(dialog, /^connector name$/i, connectorName)
      await fillLabeledField(dialog, /^paired agent name$/i, pairedAgentName)

      await clickWizardPrimaryCreate(dialog)

      await expect(wizardDialog(page)).toHaveCount(0)
      await expect(page.locator('[data-slot="sheet-content"]')).toBeVisible()

      const graph = await fetchGraph(request)
      const nodes = graphNodes(graph)
      const edges = graphEdges(graph)

      const pairedAgent = nodes.find(
        (n) =>
          n.title === pairedAgentName && n.node_type === 'agent' && n.kind === 'agent-llm',
      )
      const connector = nodes.find(
        (n) => n.title === connectorName && n.node_type === 'agent' && n.kind === 'connector',
      )

      expect(pairedAgent, 'E2E paired LLM agent node must exist on graph').toBeDefined()
      expect(connector, 'E2E Jira connector node must exist on graph').toBeDefined()

      const wired = edges.some(
        (edge) => edge.source === pairedAgent!.id && edge.target === connector!.id,
      )
      expect(wired, 'graph.edges must wire paired agent → connector for Jira Push').toBe(true)
    } finally {
      await cleanupE2ENodes(request)
    }
  })

  test('Back button navigates cleanly through every wizard step back to Step 1', async ({
    page,
  }) => {
    await waitForOperationalMap(page)
    const dialog = await openNewNodeWizard(page)

    // Basic Agent: Step 1 -> Step 2 -> Step 3 -> Back -> Step 2 -> Back -> Step 1
    await dialog.getByRole('button', { name: /^basic agent\b/i }).click()
    await expect(dialog.getByRole('button', { name: /^blank\b/i })).toBeVisible()
    await dialog.getByRole('button', { name: /^blank\b/i }).click()
    await expect(dialog.getByLabel(/^department$/i)).toBeVisible()

    await dialog.getByRole('button', { name: /^back$/i }).click()
    await expect(dialog.getByRole('button', { name: /^blank\b/i })).toBeVisible()

    await dialog.getByRole('button', { name: /^back$/i }).click()
    await expect(dialog.getByRole('heading', { name: 'Agent' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /^connector\b/i })).toBeVisible()

    // Connector: Step 1 -> Step 2 -> Step 3 -> Step 4 -> Back -> Step 3 -> Back -> Step 2 -> Back -> Step 1
    await dialog.getByRole('button', { name: /^connector\b/i }).click()
    await expect(dialog.getByPlaceholder('Search connectors')).toBeVisible()
    await dialog.getByRole('button', { name: /^jira\b/i }).click()
    await dialog.getByRole('button', { name: /^push\b/i }).click()
    await dialog.getByRole('button', { name: /^blank agent\b/i }).click()
    await expect(dialog.getByLabel(/^connector name$/i)).toBeVisible()

    await dialog.getByRole('button', { name: /^back$/i }).click()
    await expect(dialog.getByRole('button', { name: /^blank agent\b/i })).toBeVisible()

    await dialog.getByRole('button', { name: /^back$/i }).click()
    await expect(dialog.getByPlaceholder('Search connectors')).toBeVisible()

    await dialog.getByRole('button', { name: /^back$/i }).click()
    await expect(dialog.getByRole('heading', { name: 'Context' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: /^basic agent\b/i })).toBeVisible()
  })
})