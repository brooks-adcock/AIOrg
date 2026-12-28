import { useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ExternalLinkIcon, RefreshCwIcon } from 'lucide-react'
import { toast } from 'sonner'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { apiBase, parseApiError, selectClassName } from '@/lib/api'
import { departmentLabel } from '@/lib/graph-types'
import { cn } from '@/lib/utils'

const AIORG_TOKENS_PER_USD = 10_000

const CATALOG_PACK_ORDER = [
  'starter_100',
  'growth_500',
  'scale_2000',
  'enterprise_10000',
] as const

const SOURCE_TYPE_LABEL: Record<string, string> = {
  agent_run: 'Agent run',
  chat_turn: 'Chat turn',
  agent_session: 'Agent session',
  document_commit: 'Document commit',
  compute: 'Compute',
  mcp_tool: 'MCP tool',
  embedding: 'Embedding',
}

type BillingPeriodDays = 7 | 30 | 90

type TokenPack = {
  pack_id: string
  name: string
  paid_usd: number
  bonus_pct: number
  tokens_granted: number
  usd_equivalent_value: number
}

type BillingOverviewResponse = {
  billing: {
    tenant_id: string
    slug: string
    name: string
    status: string
    token_balance: number
    monthly_token_budget: number | null
    billing_email: string | null
    auto_reload_enabled: boolean
    auto_reload_threshold_tokens: number
    auto_reload_pack_id: string
    auto_reload: {
      enabled: boolean
      threshold_tokens: number
      pack_id: string
    }
    payment_method: {
      brand: string | null
      last4: string | null
      exp_month: number | null
      exp_year: number | null
    } | null
  }
  packs:
    | TokenPack[]
    | { catalog: TokenPack[]; custom_limits?: { min_usd: number; max_usd: number } }
  usage_summary: {
    period_days: number
    total_tokens: number
    by_source: Array<{ source_type: string; aiorg_tokens: number; event_count: number }>
    by_department: Array<{ department: string; aiorg_tokens: number; event_count: number }>
    by_node: Array<{
      agent_id: string
      agent_slug: string
      agent_name: string
      department: string
      aiorg_tokens: number
      event_count: number
    }>
    daily_burn: Array<{ day: string; aiorg_tokens: number }>
  }
  ledger: Array<{
    id: string
    entry_type: string
    amount_tokens: number
    balance_after_tokens: number
    paid_amount_usd: number
    bonus_pct: number
    pack_id: string | null
    description: string
    invoice_pdf_url: string | null
    hosted_invoice_url: string | null
    created_at: string
  }>
  is_admin: boolean
  stripe_publishable_key: string
}

const tableHeadClass = 'border-b border-border px-3 py-2 text-left text-xs text-muted-foreground'
const tableCellClass = 'border-b border-border px-3 py-2 align-top text-sm'

function queryErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

function formatAiorgTokens(value: number): string {
  return `${value.toLocaleString('en-US', { maximumFractionDigits: 2 })} AIOrg Tokens`
}

function formatUsd(value: number): string {
  return value.toLocaleString('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  })
}

function formatUsdDetailed(value: number): string {
  return value.toLocaleString('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

function bonusPctForAmount(paidUsd: number): number {
  if (paidUsd < 500) return 0
  if (paidUsd < 2000) return 5
  if (paidUsd < 10000) return 10
  return 15
}

function calculateCustomPackPreview(paidUsd: number) {
  const bonus_pct = bonusPctForAmount(paidUsd)
  const usd_equivalent_value = paidUsd * (1 + bonus_pct / 100)
  const tokens_granted = usd_equivalent_value * AIORG_TOKENS_PER_USD
  return { bonus_pct, usd_equivalent_value, tokens_granted }
}

function formatLedgerDate(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function entryTypeLabel(entryType: string): string {
  return entryType
    .split('_')
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

async function fetchBillingOverview(days: BillingPeriodDays): Promise<BillingOverviewResponse> {
  const res = await fetch(`${apiBase}/v1/billing/overview?days=${days}`)
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as BillingOverviewResponse
}

export function UsageBillingView() {
  const queryClient = useQueryClient()
  const [periodDays, setPeriodDays] = useState<BillingPeriodDays>(30)
  const [actionMessage, setActionMessage] = useState<string | null>(null)
  const [customAmountRaw, setCustomAmountRaw] = useState('100')
  const [busyKey, setBusyKey] = useState<string | null>(null)

  const [autoReloadEnabled, setAutoReloadEnabled] = useState(false)
  const [autoReloadThreshold, setAutoReloadThreshold] = useState('')
  const [autoReloadPackId, setAutoReloadPackId] = useState('starter_100')
  const [billingEmail, setBillingEmail] = useState('')
  const [monthlyBudget, setMonthlyBudget] = useState('')
  const [clearMonthlyBudget, setClearMonthlyBudget] = useState(false)

  const billingQuery = useQuery({
    queryKey: ['billing', periodDays],
    queryFn: () => fetchBillingOverview(periodDays),
  })

  const data = billingQuery.data
  const isAdmin = data?.is_admin ?? false

  useEffect(() => {
    if (!data?.billing) return
    const b = data.billing
    setAutoReloadEnabled(b.auto_reload_enabled)
    setAutoReloadThreshold(String(b.auto_reload_threshold_tokens ?? ''))
    setAutoReloadPackId(b.auto_reload_pack_id || 'starter_100')
    setBillingEmail(b.billing_email ?? '')
    setMonthlyBudget(
      b.monthly_token_budget != null ? String(b.monthly_token_budget) : '',
    )
    setClearMonthlyBudget(false)
  }, [data?.billing])

  const catalogPacks = useMemo(() => {
    const rawPacks = Array.isArray(data?.packs)
      ? data.packs
      : (data?.packs?.catalog ?? [])
    const byId = new Map(rawPacks.map((p) => [p.pack_id, p]))
    return CATALOG_PACK_ORDER.map((id) => byId.get(id)).filter(
      (p): p is TokenPack => p != null,
    )
  }, [data?.packs])

  const customAmountUsd = useMemo(() => {
    const n = Number.parseFloat(customAmountRaw)
    if (!Number.isFinite(n)) return null
    return n
  }, [customAmountRaw])

  const customPreview = useMemo(() => {
    if (customAmountUsd == null) return null
    if (customAmountUsd < 25 || customAmountUsd > 100_000) return null
    return calculateCustomPackPreview(customAmountUsd)
  }, [customAmountUsd])

  const customAmountValid =
    customAmountUsd != null && customAmountUsd >= 25 && customAmountUsd <= 100_000

  function openStripeAction(url: string, label: string) {
    setActionMessage(url)
    window.open(url, '_blank', 'noopener,noreferrer')
    toast.success(label, { description: 'Opened Stripe in a new tab.' })
  }

  async function runBillingAction(
    key: string,
    action: () => Promise<void>,
    successToast?: string,
  ) {
    setBusyKey(key)
    try {
      await action()
      if (successToast) toast.success(successToast)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusyKey(null)
    }
  }

  async function postCheckout(packId: string, customAmount?: number) {
    await runBillingAction(`checkout-${packId}`, async () => {
      const body: { pack_id: string; custom_amount_usd?: number } = { pack_id: packId }
      if (packId === 'custom' && customAmount != null) {
        body.custom_amount_usd = customAmount
      }
      const res = await fetch(`${apiBase}/v1/billing/checkout-session`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      const payload = (await res.json()) as { url?: string }
      if (!payload.url) throw new Error('No checkout URL returned')
      openStripeAction(payload.url, 'Checkout started')
    })
  }

  async function postSetupSession() {
    await runBillingAction('setup', async () => {
      const res = await fetch(`${apiBase}/v1/billing/setup-session`, { method: 'POST' })
      if (!res.ok) throw new Error(await parseApiError(res))
      const payload = (await res.json()) as { url?: string }
      if (!payload.url) throw new Error('No setup URL returned')
      openStripeAction(payload.url, 'Card setup started')
    })
  }

  async function postPortalSession() {
    await runBillingAction('portal', async () => {
      const res = await fetch(`${apiBase}/v1/billing/portal-session`, { method: 'POST' })
      if (!res.ok) throw new Error(await parseApiError(res))
      const payload = (await res.json()) as { url?: string }
      if (!payload.url) throw new Error('No portal URL returned')
      openStripeAction(payload.url, 'Stripe portal opened')
    })
  }

  async function saveSettings() {
    await runBillingAction('settings', async () => {
      const threshold = Number.parseFloat(autoReloadThreshold)
      const body: Record<string, unknown> = {
        auto_reload_enabled: autoReloadEnabled,
        auto_reload_threshold_tokens: Number.isFinite(threshold) ? threshold : 0,
        auto_reload_pack_id: autoReloadPackId,
        billing_email: billingEmail.trim() || null,
      }
      if (clearMonthlyBudget) {
        body.clear_monthly_token_budget = true
      } else if (monthlyBudget.trim()) {
        const budget = Number.parseFloat(monthlyBudget)
        if (Number.isFinite(budget)) body.monthly_token_budget = budget
      }
      const res = await fetch(`${apiBase}/v1/billing/settings`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['billing'] })
    }, 'Billing settings saved')
  }

  const controlsDisabled = !isAdmin || busyKey != null

  return (
    <ScrollArea className="h-full">
      <div className="mx-auto max-w-6xl space-y-6 p-6">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h1 className="text-lg font-semibold">Usage & Billing</h1>
            <p className="text-sm text-muted-foreground">
              AIOrg Token balance, purchases, consumption, and billing settings.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex rounded-md border border-border p-0.5">
              {([7, 30, 90] as const).map((d) => (
                <Button
                  key={d}
                  type="button"
                  size="sm"
                  variant={periodDays === d ? 'secondary' : 'ghost'}
                  className="h-8 px-3"
                  onClick={() => setPeriodDays(d)}
                >
                  {d}d
                </Button>
              ))}
            </div>
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="gap-1.5"
              disabled={billingQuery.isFetching}
              onClick={() => void billingQuery.refetch()}
            >
              <RefreshCwIcon
                className={cn('size-4', billingQuery.isFetching && 'animate-spin')}
              />
              Refresh
            </Button>
          </div>
        </div>

        {!isAdmin && data ? (
          <div
            data-testid="billing-readonly-banner"
            className="rounded-md border border-border bg-muted px-4 py-3 text-sm text-muted-foreground"
          >
            You have read-only access to billing. Contact a tenant admin to purchase packs or
            change settings.
          </div>
        ) : null}

        {actionMessage ? (
          <div
            data-testid="billing-action-message"
            className="rounded-md border border-border bg-card px-4 py-2 text-sm text-muted-foreground"
          >
            Stripe action URL:{' '}
            <span className="break-all font-mono text-foreground">{actionMessage}</span>
          </div>
        ) : null}

        {billingQuery.isLoading ? (
          <BillingSkeleton />
        ) : billingQuery.isError ? (
          <p className="text-sm text-destructive">{queryErrorMessage(billingQuery.error)}</p>
        ) : data ? (
          <>
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <Card data-testid="billing-token-balance">
                <CardHeader className="gap-1 px-4 py-0 pt-4">
                  <CardDescription>Current balance</CardDescription>
                  <CardTitle className="text-xl">
                    {formatAiorgTokens(data.billing.token_balance)}
                  </CardTitle>
                </CardHeader>
                <CardContent className="px-4 pb-4 pt-2">
                  <Badge variant="secondary" className="capitalize">
                    {data.billing.status.replace(/_/g, ' ')}
                  </Badge>
                </CardContent>
              </Card>

              <Card data-testid="billing-period-tokens">
                <CardHeader className="gap-1 px-4 py-0 pt-4">
                  <CardDescription>Period consumption ({periodDays}d)</CardDescription>
                  <CardTitle className="text-xl">
                    {formatAiorgTokens(data.usage_summary.total_tokens)}
                  </CardTitle>
                </CardHeader>
                <CardContent className="px-4 pb-4 pt-2 text-xs text-muted-foreground">
                  {data.usage_summary.period_days} day window from API
                </CardContent>
              </Card>

              <Card data-testid="billing-payment-method">
                <CardHeader className="gap-1 px-4 py-0 pt-4">
                  <CardDescription>Saved payment method</CardDescription>
                  <CardTitle className="text-base font-medium">
                    {data.billing.payment_method?.last4 ? (
                      <>
                        <span className="capitalize">
                          {data.billing.payment_method.brand ?? 'Card'}
                        </span>{' '}
                        •••• {data.billing.payment_method.last4}
                        {data.billing.payment_method.exp_month != null &&
                        data.billing.payment_method.exp_year != null ? (
                          <span className="text-sm font-normal text-muted-foreground">
                            {' '}
                            · exp {data.billing.payment_method.exp_month}/
                            {data.billing.payment_method.exp_year}
                          </span>
                        ) : null}
                      </>
                    ) : (
                      <span className="text-muted-foreground">No card on file</span>
                    )}
                  </CardTitle>
                </CardHeader>
                <CardContent className="flex flex-wrap gap-2 px-4 pb-4">
                  <Button
                    data-testid="billing-setup-card-btn"
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={controlsDisabled}
                    onClick={() => void postSetupSession()}
                  >
                    Save Card
                  </Button>
                  <Button
                    data-testid="billing-portal-btn"
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={controlsDisabled}
                    onClick={() => void postPortalSession()}
                  >
                    Stripe Portal
                  </Button>
                </CardContent>
              </Card>

              <Card data-testid="billing-auto-reload-status">
                <CardHeader className="gap-1 px-4 py-0 pt-4">
                  <CardDescription>Auto-reload</CardDescription>
                  <CardTitle className="text-base font-medium">
                    {data.billing.auto_reload_enabled ? 'Enabled' : 'Disabled'}
                  </CardTitle>
                </CardHeader>
                <CardContent className="space-y-1 px-4 pb-4 text-sm text-muted-foreground">
                  {data.billing.auto_reload_enabled ? (
                    <>
                      <p>
                        Below {formatAiorgTokens(data.billing.auto_reload_threshold_tokens)}
                      </p>
                      <p className="capitalize">Pack: {data.billing.auto_reload_pack_id}</p>
                    </>
                  ) : (
                    <p>Turn on in settings to avoid balance outages.</p>
                  )}
                </CardContent>
              </Card>
            </div>

            <section data-testid="billing-packs-section" className="space-y-4">
              <div>
                <h2 className="text-base font-semibold">Buy AIOrg Token Packs</h2>
                <p className="text-sm text-muted-foreground">
                  Prepaid packs add AIOrg Tokens to your balance. USD prices are processed by
                  Stripe.
                </p>
              </div>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                {catalogPacks.map((pack) => (
                  <Card key={pack.pack_id}>
                    <CardHeader className="gap-1 px-4 py-0 pt-4">
                      <CardTitle className="text-base">{pack.name}</CardTitle>
                      <CardDescription className="text-lg font-semibold text-foreground">
                        {formatUsd(pack.paid_usd)}
                      </CardDescription>
                    </CardHeader>
                    <CardContent className="space-y-3 px-4 pb-4">
                      {pack.bonus_pct > 0 ? (
                        <Badge variant="secondary">+{pack.bonus_pct}% bonus</Badge>
                      ) : null}
                      <p className="text-sm">{formatAiorgTokens(pack.tokens_granted)}</p>
                      <Button
                        data-testid={`buy-pack-${pack.pack_id}`}
                        type="button"
                        size="sm"
                        className="w-full"
                        disabled={controlsDisabled}
                        onClick={() => void postCheckout(pack.pack_id)}
                      >
                        Buy
                      </Button>
                    </CardContent>
                  </Card>
                ))}
              </div>

              <Card>
                <CardHeader className="px-4">
                  <CardTitle className="text-base">Custom top-up</CardTitle>
                  <CardDescription>
                    {formatUsd(25)}–{formatUsd(100_000)} — tier bonus applies automatically.
                  </CardDescription>
                </CardHeader>
                <CardContent className="flex flex-col gap-4 px-4 pb-4 sm:flex-row sm:items-end">
                  <div className="min-w-0 flex-1 space-y-2">
                    <Label htmlFor="custom-amount-input">Amount (USD)</Label>
                    <Input
                      id="custom-amount-input"
                      data-testid="custom-amount-input"
                      type="number"
                      min={25}
                      max={100000}
                      step="1"
                      value={customAmountRaw}
                      disabled={!isAdmin}
                      onChange={(e) => setCustomAmountRaw(e.target.value)}
                    />
                  </div>
                  <div className="min-w-0 flex-1 space-y-1 text-sm">
                    {customPreview ? (
                      <>
                        <p>
                          Bonus:{' '}
                          <span className="font-medium text-foreground">
                            {customPreview.bonus_pct > 0
                              ? `+${customPreview.bonus_pct}%`
                              : 'None'}
                          </span>
                        </p>
                        <p className="font-medium text-foreground">
                          {formatAiorgTokens(customPreview.tokens_granted)}
                        </p>
                      </>
                    ) : (
                      <p className="text-muted-foreground">Enter $25–$100,000 for a preview.</p>
                    )}
                  </div>
                  <Button
                    data-testid="buy-pack-custom"
                    type="button"
                    disabled={controlsDisabled || !customAmountValid}
                    onClick={() =>
                      customAmountUsd != null && void postCheckout('custom', customAmountUsd)
                    }
                  >
                    Buy Custom Pack
                  </Button>
                </CardContent>
              </Card>
            </section>

            <Card data-testid="billing-settings-form">
              <CardHeader className="px-4">
                <CardTitle className="text-base">Auto-reload & monthly budget</CardTitle>
                <CardDescription>
                  Optional caps and automatic pack purchases when balance runs low.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4 px-4 pb-4">
                <label className="flex cursor-pointer items-center gap-2 text-sm">
                  <input
                    data-testid="auto-reload-toggle"
                    type="checkbox"
                    className="size-4 rounded border border-input"
                    checked={autoReloadEnabled}
                    disabled={!isAdmin}
                    onChange={(e) => setAutoReloadEnabled(e.target.checked)}
                  />
                  Enable auto-reload
                </label>

                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label htmlFor="auto-reload-threshold-input">Threshold (AIOrg Tokens)</Label>
                    <Input
                      id="auto-reload-threshold-input"
                      data-testid="auto-reload-threshold-input"
                      type="number"
                      min={0}
                      value={autoReloadThreshold}
                      disabled={!isAdmin}
                      onChange={(e) => setAutoReloadThreshold(e.target.value)}
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="auto-reload-pack-select">Reload pack</Label>
                    <select
                      id="auto-reload-pack-select"
                      data-testid="auto-reload-pack-select"
                      className={selectClassName}
                      value={autoReloadPackId}
                      disabled={!isAdmin}
                      onChange={(e) => setAutoReloadPackId(e.target.value)}
                    >
                      {catalogPacks.map((pack) => (
                        <option key={pack.pack_id} value={pack.pack_id}>
                          {pack.name} ({formatUsd(pack.paid_usd)})
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="billing-email-input">Billing email (optional)</Label>
                    <Input
                      id="billing-email-input"
                      type="email"
                      value={billingEmail}
                      disabled={!isAdmin}
                      onChange={(e) => setBillingEmail(e.target.value)}
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="monthly-budget-input">Monthly token budget (optional)</Label>
                    <Input
                      id="monthly-budget-input"
                      type="number"
                      min={0}
                      value={monthlyBudget}
                      disabled={!isAdmin || clearMonthlyBudget}
                      onChange={(e) => setMonthlyBudget(e.target.value)}
                    />
                    <label className="flex items-center gap-2 text-xs text-muted-foreground">
                      <input
                        type="checkbox"
                        className="size-4 rounded border border-input"
                        checked={clearMonthlyBudget}
                        disabled={!isAdmin}
                        onChange={(e) => setClearMonthlyBudget(e.target.checked)}
                      />
                      Clear monthly budget cap on save
                    </label>
                  </div>
                </div>

                <Button
                  data-testid="save-billing-settings-btn"
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void saveSettings()}
                >
                  Save Settings
                </Button>
              </CardContent>
            </Card>

            <section data-testid="billing-usage-breakdown" className="space-y-3">
              <h2 className="text-base font-semibold">Usage breakdown (AIOrg Tokens)</h2>
              <Tabs defaultValue="source">
                <TabsList>
                  <TabsTrigger value="source">Source</TabsTrigger>
                  <TabsTrigger value="department">Department</TabsTrigger>
                  <TabsTrigger value="node">Node / Agent</TabsTrigger>
                </TabsList>
                <TabsContent value="source">
                  <UsageTable
                    rows={data.usage_summary.by_source.map((row) => ({
                      key: row.source_type,
                      label: SOURCE_TYPE_LABEL[row.source_type] ?? row.source_type,
                      tokens: row.aiorg_tokens,
                      events: row.event_count,
                    }))}
                    emptyMessage="No usage recorded for this period."
                  />
                </TabsContent>
                <TabsContent value="department">
                  <UsageTable
                    rows={data.usage_summary.by_department.map((row) => ({
                      key: row.department,
                      label: departmentLabel(row.department),
                      tokens: row.aiorg_tokens,
                      events: row.event_count,
                    }))}
                    emptyMessage="No department usage for this period."
                  />
                </TabsContent>
                <TabsContent value="node">
                  <UsageTable
                    rows={data.usage_summary.by_node.map((row) => ({
                      key: row.agent_id,
                      label: row.agent_name || row.agent_slug,
                      sublabel: departmentLabel(row.department),
                      tokens: row.aiorg_tokens,
                      events: row.event_count,
                    }))}
                    emptyMessage="No per-node usage for this period."
                  />
                </TabsContent>
              </Tabs>
            </section>

            <section className="space-y-3">
              <h2 className="text-base font-semibold">Token ledger & invoices</h2>
              <div
                data-testid="billing-ledger-table"
                className="overflow-x-auto rounded-md border border-border"
              >
                <table className="w-full min-w-max border-collapse">
                  <thead>
                    <tr>
                      <th className={tableHeadClass}>Date</th>
                      <th className={tableHeadClass}>Type</th>
                      <th className={tableHeadClass}>Description</th>
                      <th className={tableHeadClass}>Token change</th>
                      <th className={tableHeadClass}>Balance after</th>
                      <th className={tableHeadClass}>USD paid</th>
                      <th className={tableHeadClass}>Invoice</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.ledger.length === 0 ? (
                      <tr>
                        <td
                          colSpan={7}
                          className="px-3 py-6 text-center text-sm text-muted-foreground"
                        >
                          No ledger entries yet.
                        </td>
                      </tr>
                    ) : (
                      data.ledger.map((entry) => {
                        const delta =
                          entry.amount_tokens >= 0
                            ? `+${formatAiorgTokens(entry.amount_tokens)}`
                            : `−${formatAiorgTokens(Math.abs(entry.amount_tokens))}`
                        const invoiceUrl =
                          entry.hosted_invoice_url || entry.invoice_pdf_url || null
                        return (
                          <tr key={entry.id}>
                            <td className={tableCellClass}>{formatLedgerDate(entry.created_at)}</td>
                            <td className={tableCellClass}>
                              <Badge variant="outline">{entryTypeLabel(entry.entry_type)}</Badge>
                            </td>
                            <td className={cn(tableCellClass, 'max-w-xs')}>{entry.description}</td>
                            <td className={tableCellClass}>{delta}</td>
                            <td className={tableCellClass}>
                              {formatAiorgTokens(entry.balance_after_tokens)}
                            </td>
                            <td className={tableCellClass}>
                              {entry.paid_amount_usd > 0
                                ? formatUsdDetailed(entry.paid_amount_usd)
                                : '—'}
                            </td>
                            <td className={tableCellClass}>
                              {invoiceUrl ? (
                                <a
                                  href={invoiceUrl}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline"
                                >
                                  View
                                  <ExternalLinkIcon className="size-3" />
                                </a>
                              ) : (
                                '—'
                              )}
                            </td>
                          </tr>
                        )
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        ) : null}
      </div>
    </ScrollArea>
  )
}

function UsageTable({
  rows,
  emptyMessage,
}: {
  rows: Array<{
    key: string
    label: string
    sublabel?: string
    tokens: number
    events: number
  }>
  emptyMessage: string
}) {
  if (rows.length === 0) {
    return <p className="text-sm text-muted-foreground">{emptyMessage}</p>
  }
  return (
    <div className="overflow-x-auto rounded-md border border-border">
      <table className="w-full border-collapse">
        <thead>
          <tr>
            <th className={tableHeadClass}>Name</th>
            <th className={tableHeadClass}>AIOrg Tokens</th>
            <th className={tableHeadClass}>Events</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <td className={tableCellClass}>
                <div className="font-medium">{row.label}</div>
                {row.sublabel ? (
                  <div className="text-xs text-muted-foreground">{row.sublabel}</div>
                ) : null}
              </td>
              <td className={tableCellClass}>{formatAiorgTokens(row.tokens)}</td>
              <td className={tableCellClass}>{row.events.toLocaleString('en-US')}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function BillingSkeleton() {
  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <Card key={i}>
            <CardHeader className="px-4 pt-4">
              <Skeleton className="h-3 w-24" />
              <Skeleton className="h-8 w-40" />
            </CardHeader>
          </Card>
        ))}
      </div>
      <Separator />
      <Skeleton className="h-40 w-full" />
    </div>
  )
}
