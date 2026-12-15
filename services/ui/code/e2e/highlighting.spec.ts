import { test, expect, type Locator, type Page } from '@playwright/test'

const GRAPH_DISPLAY_SESSION_KEY = 'aiorg:graph-display-mode'

const MOCK_GRAPH = {
  nodes: [
    {
      id: 'ctx-1',
      node_type: 'context',
      kind: 'collection',
      title: 'Account & Prospect Conversations',
      subtitle: 'Transcripts of prospect and customer calls',
      collection_mode: 'append_only',
      open_flag_count: 1,
      is_enabled: true,
      department: 'sales',
      x: 100,
      y: 100,
    },
    {
      id: 'agent-off',
      node_type: 'agent',
      kind: 'agent-llm',
      title: 'Off Agent',
      subtitle: 'Disabled',
      is_enabled: false,
      status: 'off',
      department: 'sales',
      x: 420,
      y: 60,
    },
    {
      id: 'agent-on',
      node_type: 'agent',
      kind: 'agent-llm',
      title: 'On Agent',
      subtitle: 'Idle ready',
      is_enabled: true,
      status: 'succeeded',
      department: 'sales',
      x: 420,
      y: 240,
    },
    {
      id: 'agent-active',
      node_type: 'agent',
      kind: 'agent-llm',
      title: 'Active Agent',
      subtitle: 'Running now',
      is_enabled: true,
      status: 'running',
      department: 'sales',
      x: 420,
      y: 420,
    },
    {
      id: 'ctx-out',
      node_type: 'context',
      kind: 'document',
      title: 'Downstream Doc',
      subtitle: 'Output',
      schema_ref: 'specialist.crm_account',
      is_enabled: true,
      department: 'sales',
      x: 780,
      y: 240,
    },
  ],
  edges: [
    { id: 'e-off', source: 'agent-off', target: 'ctx-out' },
    { id: 'e-on', source: 'agent-on', target: 'ctx-out' },
    { id: 'e-active', source: 'agent-active', target: 'ctx-out' },
  ],
} as const

async function installSyntheticGraphMocks(page: Page): Promise<void> {
  await page.route('**/v1/seed/dogfood', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue()
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: '{}',
    })
  })

  await page.route('**/v1/graph', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue()
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(MOCK_GRAPH),
    })
  })
}

async function gotoMockedOperationalMap(
  page: Page,
  options?: { sessionStorage?: Record<string, string> },
): Promise<void> {
  if (options?.sessionStorage) {
    await page.addInitScript((entries) => {
      for (const [storageKey, value] of Object.entries(entries)) {
        window.sessionStorage.setItem(storageKey, value)
      }
    }, options.sessionStorage)
  }
  await installSyntheticGraphMocks(page)
  await page.goto('/')
  await page.locator('.react-flow__node').first().waitFor({ state: 'visible', timeout: 30_000 })
}

function displayModeTrigger(page: Page): Locator {
  return page.getByRole('button', { name: 'Display Mode' })
}

async function openDisplayModeMenu(page: Page): Promise<void> {
  await displayModeTrigger(page).click()
  await expect(page.getByRole('menu')).toBeVisible()
}

async function selectDisplayMode(page: Page, mode: 'node_type' | 'status'): Promise<void> {
  await openDisplayModeMenu(page)
  const label = mode === 'node_type' ? 'Color by Node Type' : 'Color by Status'
  await page.getByRole('menuitemradio', { name: label }).click()
  await expect(page.getByRole('menu')).toBeHidden()
}

function displayModeMenuItem(page: Page, label: 'Color by Node Type' | 'Color by Status'): Locator {
  return page.getByRole('menuitemradio', { name: label })
}

function graphNode(page: Page, nodeId: string): Locator {
  return page.locator(`.react-flow__node[data-id="${nodeId}"]`)
}

function graphEdge(page: Page, edgeId: string): Locator {
  return page.locator(`.react-flow__edge[data-id="${edgeId}"]`)
}

function nodeCardChrome(node: Locator): Locator {
  return node.locator('div.rounded-lg.border').first()
}

function nodeCardHeader(node: Locator): Locator {
  return node.locator('div.border-b').first()
}

async function readCardChromeStyles(card: Locator): Promise<{
  borderColor: string
  opacity: number
  animationName: string
  className: string
}> {
  return card.evaluate((el) => {
    const style = getComputedStyle(el)
    return {
      borderColor: style.borderColor,
      opacity: Number.parseFloat(style.opacity),
      animationName: style.animationName,
      className: el.className,
    }
  })
}

async function expectBoxBelowTitle(
  title: Locator,
  below: Locator,
  tolerancePx = 2,
): Promise<void> {
  const [titleBox, belowBox] = await Promise.all([title.boundingBox(), below.boundingBox()])
  expect(titleBox, 'title must be visible').not.toBeNull()
  expect(belowBox, 'element must be visible below title').not.toBeNull()
  const titleBottom = titleBox!.y + titleBox!.height
  expect(belowBox!.y).toBeGreaterThanOrEqual(titleBottom - tolerancePx)
}

test.describe('Graph display mode & highlighting (mocked graph)', () => {
  test('Display Mode defaults to Color by Node Type on a fresh session', async ({ page }) => {
    await gotoMockedOperationalMap(page)
    const trigger = displayModeTrigger(page)
    await expect(trigger).toBeVisible()
    await expect(trigger).toContainText('Node Type')
    await expect(
      page.evaluate((key) => window.sessionStorage.getItem(key), GRAPH_DISPLAY_SESSION_KEY),
    ).resolves.toBeNull()

    await openDisplayModeMenu(page)
    await expect(displayModeMenuItem(page, 'Color by Node Type')).toHaveAttribute(
      'aria-checked',
      'true',
    )
    await page.keyboard.press('Escape')
  })

  test('Display Mode offers Color by Node Type and Color by Status', async ({ page }) => {
    await gotoMockedOperationalMap(page)
    await openDisplayModeMenu(page)
    const nodeTypeItem = displayModeMenuItem(page, 'Color by Node Type')
    const statusItem = displayModeMenuItem(page, 'Color by Status')
    await expect(nodeTypeItem).toBeVisible()
    await expect(statusItem).toBeVisible()
    await expect(nodeTypeItem).toContainText('Construction')
    await expect(statusItem).toContainText('Monitoring')
    await expect(page.getByRole('menuitemradio')).toHaveCount(2)
    await page.keyboard.press('Escape')
  })

  test('Color by Status persists in sessionStorage across reload', async ({ page }) => {
    await gotoMockedOperationalMap(page)
    await selectDisplayMode(page, 'status')
    await expect(displayModeTrigger(page)).toContainText('Status')
    await expect
      .poll(() => page.evaluate((key) => window.sessionStorage.getItem(key), GRAPH_DISPLAY_SESSION_KEY))
      .toBe('status')

    await page.reload()
    await page.locator('.react-flow__node').first().waitFor({ state: 'visible', timeout: 30_000 })
    await expect(displayModeTrigger(page)).toContainText('Status')
    await expect(
      page.evaluate((key) => window.sessionStorage.getItem(key), GRAPH_DISPLAY_SESSION_KEY),
    ).resolves.toBe('status')
  })

  test('collection and agent cards keep pills below the title (no header collision)', async ({
    page,
  }) => {
    await gotoMockedOperationalMap(page)

    const ctxCard = graphNode(page, 'ctx-1')
    const header = nodeCardHeader(ctxCard)
    const title = ctxCard.getByText('Account & Prospect Conversations')
    const appendPill = ctxCard.getByText('Append-only', { exact: true })
    const flagBadge = ctxCard.locator('[class*="destructive"]').filter({ hasText: /^1$/ })

    await expect(header.getByText('Collection', { exact: true })).toBeVisible()
    await expect(header.getByText('Append-only', { exact: true })).toHaveCount(0)
    await expect(header.locator('[class*="destructive"]').filter({ hasText: /^1$/ })).toHaveCount(0)

    await expectBoxBelowTitle(title, appendPill)
    await expectBoxBelowTitle(title, flagBadge)

    const offCard = graphNode(page, 'agent-off')
    const offHeader = nodeCardHeader(offCard)
    const offTitle = offCard.getByText('Off Agent', { exact: true })
    const offPills = offCard.getByText('Off', { exact: true })

    await expect(offPills).toHaveCount(1)
    await expect(offHeader.getByText('Off', { exact: true })).toHaveCount(0)
    await expectBoxBelowTitle(offTitle, offPills)
  })

  test('Color by Node Type animates all outbound edges', async ({ page }) => {
    await gotoMockedOperationalMap(page)
    await expect(displayModeTrigger(page)).toContainText('Node Type')

    for (const edgeId of ['e-off', 'e-on', 'e-active'] as const) {
      const edge = graphEdge(page, edgeId)
      await expect(edge).toBeVisible()
      await expect(edge).toHaveClass(/\banimated\b/)
    }
  })

  test('Color by Status applies Off / On / Active node chrome and edge animation rules', async ({
    page,
  }) => {
    await gotoMockedOperationalMap(page)
    await selectDisplayMode(page, 'status')
    await expect(displayModeTrigger(page)).toContainText('Status')

    await expect(graphEdge(page, 'e-off')).toBeVisible()
    await expect(graphEdge(page, 'e-off')).not.toHaveClass(/\banimated\b/)
    await expect(graphEdge(page, 'e-on')).not.toHaveClass(/\banimated\b/)
    await expect(graphEdge(page, 'e-active')).toHaveClass(/\banimated\b/)

    const offStyles = await readCardChromeStyles(nodeCardChrome(graphNode(page, 'agent-off')))
    const onStyles = await readCardChromeStyles(nodeCardChrome(graphNode(page, 'agent-on')))
    const activeStyles = await readCardChromeStyles(nodeCardChrome(graphNode(page, 'agent-active')))

    expect(offStyles.opacity).toBeLessThan(0.75)
    expect(
      offStyles.className.includes('border-status-off') ||
        offStyles.className.includes('opacity-50') ||
        offStyles.borderColor !== onStyles.borderColor,
    ).toBe(true)

    expect(onStyles.borderColor).not.toBe(activeStyles.borderColor)
    expect(onStyles.borderColor).not.toBe(offStyles.borderColor)
    expect(activeStyles.borderColor).not.toBe(offStyles.borderColor)

    const prefersReducedMotion = await page.evaluate(
      () => window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    )
    if (!prefersReducedMotion) {
      expect(
        activeStyles.animationName !== 'none' ||
          activeStyles.className.includes('animate-pulse') ||
          activeStyles.className.includes('ring-status-running'),
      ).toBe(true)
    }
  })
})

/** React 19 dev + next-themes: benign hydration notice, not a test failure. */
const IGNORED_CONSOLE_ERROR = 'Encountered a script tag while rendering React component.'

test.describe('Graph display mode (live backend smoke)', () => {
  test('Display Mode is visible and switches to Color by Status without console errors', async ({
    page,
  }) => {
    const errors: string[] = []
    page.on('pageerror', (error) => {
      errors.push(`pageerror: ${error.message}`)
    })
    page.on('console', (message) => {
      if (message.type() !== 'error') return
      const text = message.text()
      if (text.includes(IGNORED_CONSOLE_ERROR)) return
      errors.push(`console: ${text}`)
    })

    await page.goto('/')
    await page.locator('.react-flow__node').first().waitFor({ state: 'visible', timeout: 30_000 })

    const trigger = displayModeTrigger(page)
    await expect(trigger).toBeVisible()
    await selectDisplayMode(page, 'status')
    await expect(trigger).toContainText('Status')

    await page.waitForTimeout(500)
    expect(errors, `Unexpected errors:\n${errors.join('\n')}`).toEqual([])
  })
})