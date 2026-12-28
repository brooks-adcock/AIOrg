import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { clsx, type ClassValue } from 'clsx'
import {
  AlertCircle,
  Building2,
  ChevronDown,
  ChevronRight,
  ClipboardList,
  DollarSign,
  Loader2,
  RefreshCw,
  Users,
} from 'lucide-react'
import { Fragment, useCallback, useMemo, useState } from 'react'
import { twMerge } from 'tailwind-merge'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'
const defaultStaffEmail =
  import.meta.env.VITE_BACKOFFICE_STAFF_EMAIL || 'brooks@ceptionlabs.ai'

type TabId = 'overview' | 'rates' | 'tenants' | 'audit'

type StatusBanner = { kind: 'success' | 'error'; message: string } | null

type MeResponse = {
  email: string
  display_name: string
  role: string
}

type CogsRow = {
  source_type?: string
  provider?: string
  raw_cost_usd: number
  cost_usd: number
  aiorg_tokens: number
}

type AwsBilling = {
  source: string
  project_tag: string
  budget_name: string
  monthly_budget_usd: number
  mtd_spend_usd: number
  forecasted_month_end_usd: number
  budget_utilization_pct: number
  services: { service: string; cost_usd: number }[]
  note: string | null
}

type OverviewResponse = {
  period_days: number
  prepaid_cash_collected_usd: number
  unearned_token_liability_tokens: number
  unearned_token_liability_usd: number
  earned_revenue_usd: number
  total_tokens_burned: number
  metered_cogs_usd: number
  gross_profit_usd: number
  gross_margin_pct: number
  default_margin_pct: number
  cogs_by_source: CogsRow[]
  cogs_by_provider: CogsRow[]
  daily_series: unknown[]
  tenants: unknown[]
  aws_billing: AwsBilling
  metered_aws_cogs_usd: number
  unallocated_aws_overhead_usd: number
  net_margin_usd: number
  net_margin_pct: number
}

type RateRow = {
  meter_key: string
  provider: string
  meter_kind: string
  unit: string
  display_unit: string
  display_multiplier: number
  raw_unit_cost_usd: number
  source: string
  last_synced_at: string | null
  updated_at: string | null
}

type MarginsResponse = {
  default_margin_pct: number
  updated_at: string | null
  updated_by: string | null
  tenants: {
    tenant_id: string
    slug: string
    margin_pct: number | null
    effective_margin_pct: number
  }[]
}

type TenantSummary = {
  tenant_id: string
  slug: string
  name: string
  status: 'active' | 'flagged_for_deletion' | 'purged' | string
  token_balance: number
  margin_pct: number | null
  effective_margin_pct: number
  flagged_for_deletion_at: string | null
  purge_scheduled_at: string | null
  purged_at: string | null
  total_tokens_burned: number
  total_earned_revenue_usd: number
  total_metered_cogs_usd: number
  total_prepaid_usd: number
}

type TenantDetail = TenantSummary & Record<string, unknown>

type AuditEntry = {
  id: string
  actor_id: string
  action: string
  target_tenant_id: string | null
  resource_id: string | null
  reason: string | null
  before_state: unknown
  after_state: unknown
  created_at: string
}

function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

function formatUsd(value: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value)
}

function formatNumber(value: number, decimals = 2): string {
  return new Intl.NumberFormat('en-US', {
    minimumFractionDigits: 0,
    maximumFractionDigits: decimals,
  }).format(value)
}

function formatPct(value: number): string {
  return `${formatNumber(value, 1)}%`
}

function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  try {
    return new Intl.DateTimeFormat('en-US', {
      dateStyle: 'medium',
      timeStyle: 'short',
    }).format(new Date(iso))
  } catch {
    return iso
  }
}

function displayUnitRate(rate: RateRow): number {
  return rate.raw_unit_cost_usd * rate.display_multiplier
}

function reasonValid(reason: string): boolean {
  return reason.trim().length > 0
}

async function apiFetch<T>(
  path: string,
  staffEmail: string,
  init?: RequestInit,
): Promise<T> {
  const headers = new Headers(init?.headers)
  headers.set('X-Backoffice-Staff', staffEmail)
  if (init?.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const res = await fetch(`${apiBase}${path}`, { ...init, headers })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = (await res.json()) as { detail?: string }
      if (body.detail) detail = body.detail
    } catch {
      /* ignore */
    }
    throw new Error(detail || `Request failed (${res.status})`)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

function Card({
  className,
  children,
  title,
  subtitle,
}: {
  className?: string
  children: React.ReactNode
  title?: string
  subtitle?: string
}) {
  return (
    <section
      className={cn(
        'rounded-lg border border-border bg-card p-4 text-card-foreground shadow-sm',
        className,
      )}
    >
      {title ? (
        <header className="mb-3">
          <h2 className="text-sm font-semibold text-foreground">{title}</h2>
          {subtitle ? (
            <p className="mt-1 text-xs text-muted-foreground">{subtitle}</p>
          ) : null}
        </header>
      ) : null}
      {children}
    </section>
  )
}

function KpiCard({
  label,
  value,
  sub,
}: {
  label: string
  value: string
  sub?: string
}) {
  return (
    <Card>
      <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
        {label}
      </p>
      <p className="mt-2 text-2xl font-semibold tabular-nums text-foreground">
        {value}
      </p>
      {sub ? (
        <p className="mt-1 text-xs text-muted-foreground">{sub}</p>
      ) : null}
    </Card>
  )
}

function Button({
  className,
  variant = 'primary',
  disabled,
  children,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'destructive' | 'ghost'
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      className={cn(
        'inline-flex items-center justify-center gap-2 rounded-md px-3 py-2 text-sm font-medium transition-colors disabled:pointer-events-none disabled:opacity-50',
        variant === 'primary' &&
          'bg-primary text-primary-foreground hover:bg-primary/90',
        variant === 'secondary' &&
          'bg-secondary text-secondary-foreground hover:bg-secondary/80',
        variant === 'destructive' &&
          'bg-destructive text-destructive-foreground hover:bg-destructive/90',
        variant === 'ghost' &&
          'bg-transparent text-foreground hover:bg-muted',
        className,
      )}
      {...props}
    >
      {children}
    </button>
  )
}

function FieldLabel({ children }: { children: React.ReactNode }) {
  return (
    <label className="mb-1 block text-xs font-medium text-muted-foreground">
      {children}
    </label>
  )
}

function TextInput(props: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className="w-full rounded-md border border-border bg-background px-3 py-2 text-sm text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      {...props}
    />
  )
}

function DataTable({
  children,
  testId,
}: {
  children: React.ReactNode
  testId?: string
}) {
  return (
    <div className="overflow-x-auto rounded-md border border-border">
      <table
        data-testid={testId}
        className="w-full min-w-full border-collapse text-sm"
      >
        {children}
      </table>
    </div>
  )
}

function Th({
  children,
  className,
  ...props
}: React.ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th
      className={cn(
        'border-b border-border bg-muted px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-muted-foreground',
        className,
      )}
      {...props}
    >
      {children}
    </th>
  )
}

function Td({
  children,
  className,
  ...props
}: React.TdHTMLAttributes<HTMLTableCellElement>) {
  return (
    <td
      className={cn('border-b border-border px-3 py-2 text-foreground', className)}
      {...props}
    >
      {children}
    </td>
  )
}

function StatusBadge({ status }: { status: string }) {
  const normalized = status.toLowerCase()
  const styles =
    normalized === 'active'
      ? 'bg-status-succeeded/20 text-status-succeeded'
      : normalized === 'flagged_for_deletion'
        ? 'bg-status-pending/20 text-status-pending'
        : normalized === 'purged'
          ? 'bg-muted text-muted-foreground'
          : 'bg-secondary text-secondary-foreground'
  return (
    <span
      className={cn(
        'inline-flex rounded-full px-2 py-0.5 text-xs font-medium capitalize',
        styles,
      )}
    >
      {status.replace(/_/g, ' ')}
    </span>
  )
}

function ActionBadge({ action }: { action: string }) {
  return (
    <span className="inline-flex rounded-md bg-primary/15 px-2 py-0.5 font-mono text-xs text-primary">
      {action}
    </span>
  )
}

function JsonBlock({ value }: { value: unknown }) {
  const text = useMemo(() => {
    if (value === null || value === undefined) return '—'
    try {
      return JSON.stringify(value, null, 2)
    } catch {
      return String(value)
    }
  }, [value])
  return (
    <pre className="max-h-48 overflow-auto rounded-md bg-muted p-2 font-mono text-xs text-foreground">
      {text}
    </pre>
  )
}

function OverviewTab({
  staffEmail,
  periodDays,
  onError,
  onSuccess,
}: {
  staffEmail: string
  periodDays: number
  onError: (msg: string) => void
  onSuccess: (msg: string) => void
}) {
  const { data, isLoading, isError, error, refetch, isFetching } = useQuery({
    queryKey: ['backoffice', 'overview', periodDays],
    queryFn: () =>
      apiFetch<OverviewResponse>(
        `/v1/backoffice/overview?days=${periodDays}`,
        staffEmail,
      ),
  })

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="size-4 animate-spin" />
        Loading P&amp;L overview…
      </div>
    )
  }

  if (isError || !data) {
    return (
      <Card title="Overview unavailable">
        <p className="text-sm text-destructive">
          {(error as Error)?.message || 'Failed to load overview'}
        </p>
        <Button className="mt-3" variant="secondary" onClick={() => void refetch()}>
          Retry
        </Button>
      </Card>
    )
  }

  const aws = data.aws_billing
  const utilization = Math.min(100, Math.max(0, aws.budget_utilization_pct ?? 0))

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-lg font-semibold">P&amp;L, Usage &amp; AWS Cost</h1>
        <Button
          variant="ghost"
          disabled={isFetching}
          onClick={() => {
            void refetch()
              .then(() => onSuccess('Overview refreshed'))
              .catch((e: Error) => onError(e.message))
          }}
        >
          <RefreshCw className={cn('size-4', isFetching && 'animate-spin')} />
          Refresh
        </Button>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        <KpiCard
          label="Prepaid Cash Collected"
          value={formatUsd(data.prepaid_cash_collected_usd)}
        />
        <KpiCard
          label="Unearned Token Liability"
          value={`${formatNumber(data.unearned_token_liability_tokens, 0)} tokens`}
          sub={formatUsd(data.unearned_token_liability_usd)}
        />
        <KpiCard
          label="Earned Consumption Revenue"
          value={formatUsd(data.earned_revenue_usd)}
        />
        <KpiCard
          label="Metered COGS"
          value={formatUsd(data.metered_cogs_usd)}
          sub={`${formatNumber(data.total_tokens_burned, 0)} tokens burned`}
        />
        <KpiCard
          label="Realized Gross Profit"
          value={formatUsd(data.gross_profit_usd)}
          sub={`Margin ${formatPct(data.gross_margin_pct)}`}
        />
        <KpiCard
          label="Net Margin (after AWS)"
          value={formatUsd(data.net_margin_usd)}
          sub={`${formatPct(data.net_margin_pct)} · unallocated overhead ${formatUsd(data.unallocated_aws_overhead_usd)}`}
        />
      </div>

      <Card
        title="AWS Cost Explorer & Monthly Budget"
        subtitle={`${aws.project_tag} · ${aws.budget_name} · ${formatUsd(aws.monthly_budget_usd)} / month`}
        className="space-y-4"
      >
        <div data-testid="backoffice-aws-billing" className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-3">
            <div>
              <p className="text-xs text-muted-foreground">MTD spend</p>
              <p className="text-lg font-semibold tabular-nums">
                {formatUsd(aws.mtd_spend_usd)}
              </p>
            </div>
            <div>
              <p className="text-xs text-muted-foreground">Forecast month-end</p>
              <p className="text-lg font-semibold tabular-nums">
                {formatUsd(aws.forecasted_month_end_usd)}
              </p>
            </div>
            <div>
              <p className="text-xs text-muted-foreground">Budget utilization</p>
              <p className="text-lg font-semibold tabular-nums">
                {formatPct(utilization)}
              </p>
            </div>
          </div>
          <div>
            <div className="mb-1 flex justify-between text-xs text-muted-foreground">
              <span>Utilization</span>
              <span>{formatPct(utilization)}</span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
              <div
                className="h-full rounded-full bg-primary transition-all"
                style={{ width: `${utilization}%` }}
              />
            </div>
          </div>
          {aws.note ? (
            <p className="text-xs text-muted-foreground">{aws.note}</p>
          ) : null}
          <DataTable>
            <thead>
              <tr>
                <Th>Service</Th>
                <Th className="text-right">Cost (USD)</Th>
              </tr>
            </thead>
            <tbody>
              {aws.services.length === 0 ? (
                <tr>
                  <Td className="text-muted-foreground" >
                    <span className="col-span-2">No service breakdown</span>
                  </Td>
                  <Td />
                </tr>
              ) : (
                aws.services.map((s) => (
                  <tr key={s.service}>
                    <Td>{s.service}</Td>
                    <Td className="text-right tabular-nums">{formatUsd(s.cost_usd)}</Td>
                  </tr>
                ))
              )}
            </tbody>
          </DataTable>
          <p className="text-xs text-muted-foreground">
            Metered AWS COGS in P&amp;L: {formatUsd(data.metered_aws_cogs_usd)} · Source:{' '}
            {aws.source}
          </p>
        </div>
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Metered COGS by source">
          <DataTable>
            <thead>
              <tr>
                <Th>Source</Th>
                <Th className="text-right">Raw USD</Th>
                <Th className="text-right">Cost USD</Th>
                <Th className="text-right">Tokens</Th>
              </tr>
            </thead>
            <tbody>
              {data.cogs_by_source.map((row) => (
                <tr key={row.source_type ?? 'unknown'}>
                  <Td>{row.source_type ?? '—'}</Td>
                  <Td className="text-right tabular-nums">
                    {formatUsd(row.raw_cost_usd)}
                  </Td>
                  <Td className="text-right tabular-nums">
                    {formatUsd(row.cost_usd)}
                  </Td>
                  <Td className="text-right tabular-nums">
                    {formatNumber(row.aiorg_tokens, 0)}
                  </Td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        </Card>
        <Card title="Token burn by provider">
          <DataTable>
            <thead>
              <tr>
                <Th>Provider</Th>
                <Th className="text-right">Raw USD</Th>
                <Th className="text-right">Cost USD</Th>
                <Th className="text-right">Tokens</Th>
              </tr>
            </thead>
            <tbody>
              {data.cogs_by_provider.map((row) => (
                <tr key={row.provider ?? 'unknown'}>
                  <Td>{row.provider ?? '—'}</Td>
                  <Td className="text-right tabular-nums">
                    {formatUsd(row.raw_cost_usd)}
                  </Td>
                  <Td className="text-right tabular-nums">
                    {formatUsd(row.cost_usd)}
                  </Td>
                  <Td className="text-right tabular-nums">
                    {formatNumber(row.aiorg_tokens, 0)}
                  </Td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        </Card>
      </div>
    </div>
  )
}

function RatesTab({
  staffEmail,
  onError,
  onSuccess,
}: {
  staffEmail: string
  onError: (msg: string) => void
  onSuccess: (msg: string) => void
}) {
  const queryClient = useQueryClient()
  const [globalMargin, setGlobalMargin] = useState('')
  const [globalReason, setGlobalReason] = useState('')
  const [editingMeterKey, setEditingMeterKey] = useState<string | null>(null)
  const [rateCost, setRateCost] = useState('')
  const [rateReason, setRateReason] = useState('')
  const [syncReason, setSyncReason] = useState('')

  const ratesQuery = useQuery({
    queryKey: ['backoffice', 'rates'],
    queryFn: () =>
      apiFetch<{ rates: RateRow[] }>('/v1/backoffice/rates', staffEmail),
  })

  const marginsQuery = useQuery({
    queryKey: ['backoffice', 'margins'],
    queryFn: () => apiFetch<MarginsResponse>('/v1/backoffice/margins', staffEmail),
  })

  const defaultMargin = marginsQuery.data?.default_margin_pct

  const syncMutation = useMutation({
    mutationFn: () =>
      apiFetch<{ synced_count: number }>('/v1/backoffice/rates/sync', staffEmail, {
        method: 'POST',
        body: JSON.stringify({
          reason: syncReason.trim() || undefined,
        }),
      }),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'rates'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit-log'] })
      onSuccess(`Synced ${result.synced_count} provider rates`)
    },
    onError: (e: Error) => onError(e.message),
  })

  const patchGlobalMargin = useMutation({
    mutationFn: (body: { default_margin_pct: number; reason: string }) =>
      apiFetch('/v1/backoffice/margins/global', staffEmail, {
        method: 'PATCH',
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'margins'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'overview'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'tenants'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit-log'] })
      setGlobalReason('')
      onSuccess('Global default margin updated')
    },
    onError: (e: Error) => onError(e.message),
  })

  const patchRate = useMutation({
    mutationFn: (args: { meter_key: string; raw_unit_cost_usd: number; reason: string }) =>
      apiFetch<RateRow>(
        `/v1/backoffice/rates/${encodeURIComponent(args.meter_key)}`,
        staffEmail,
        {
          method: 'PATCH',
          body: JSON.stringify({
            raw_unit_cost_usd: args.raw_unit_cost_usd,
            reason: args.reason,
          }),
        },
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'rates'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit-log'] })
      setEditingMeterKey(null)
      setRateCost('')
      setRateReason('')
      onSuccess('Provider rate updated')
    },
    onError: (e: Error) => onError(e.message),
  })

  const displayGlobalMargin =
    globalMargin !== ''
      ? globalMargin
      : defaultMargin !== undefined
        ? String(defaultMargin)
        : ''

  const openEdit = (rate: RateRow) => {
    setEditingMeterKey(rate.meter_key)
    setRateCost(String(rate.raw_unit_cost_usd))
    setRateReason('')
  }

  const rates = ratesQuery.data?.rates ?? []

  return (
    <div className="space-y-6">
      <h1 className="text-lg font-semibold">Rates &amp; Margin</h1>

      <Card title="Global default cost-plus margin">
        <div className="grid gap-4 md:grid-cols-3">
          <div>
            <FieldLabel>Default margin %</FieldLabel>
            <TextInput
              data-testid="global-margin-input"
              type="number"
              step="0.1"
              min="0"
              value={displayGlobalMargin}
              onChange={(e) => setGlobalMargin(e.target.value)}
            />
          </div>
          <div className="md:col-span-2">
            <FieldLabel>Reason (required)</FieldLabel>
            <TextInput
              data-testid="global-margin-reason-input"
              value={globalReason}
              onChange={(e) => setGlobalReason(e.target.value)}
              placeholder="Why is this margin changing?"
            />
          </div>
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <Button
            data-testid="save-global-margin-btn"
            disabled={
              patchGlobalMargin.isPending ||
              !reasonValid(globalReason) ||
              displayGlobalMargin === ''
            }
            onClick={() => {
              const pct = Number(displayGlobalMargin)
              if (Number.isNaN(pct)) {
                onError('Enter a valid margin percentage')
                return
              }
              patchGlobalMargin.mutate({
                default_margin_pct: pct,
                reason: globalReason.trim(),
              })
            }}
          >
            {patchGlobalMargin.isPending ? (
              <Loader2 className="size-4 animate-spin" />
            ) : null}
            Save global margin
          </Button>
          {marginsQuery.data?.updated_at ? (
            <p className="text-xs text-muted-foreground">
              Last updated {formatDateTime(marginsQuery.data.updated_at)}
              {marginsQuery.data.updated_by
                ? ` by ${marginsQuery.data.updated_by}`
                : ''}
            </p>
          ) : null}
        </div>
      </Card>

      <Card
        title="Materialized provider_base_costs"
        subtitle="Catalog synced from metering defaults; manual overrides audited."
      >
        <div className="mb-4 flex flex-wrap items-end gap-3">
          <div className="min-w-0 flex-1">
            <FieldLabel>Sync reason (optional)</FieldLabel>
            <TextInput
              value={syncReason}
              onChange={(e) => setSyncReason(e.target.value)}
              placeholder="Optional note for audit log"
            />
          </div>
          <Button
            data-testid="sync-rates-btn"
            variant="secondary"
            disabled={syncMutation.isPending || ratesQuery.isLoading}
            onClick={() => syncMutation.mutate()}
          >
            {syncMutation.isPending ? (
              <Loader2 className="size-4 animate-spin" />
            ) : (
              <RefreshCw className="size-4" />
            )}
            Sync provider rates
          </Button>
        </div>

        {ratesQuery.isLoading ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            Loading rates…
          </div>
        ) : ratesQuery.isError ? (
          <p className="text-sm text-destructive">
            {(ratesQuery.error as Error).message}
          </p>
        ) : (
          <DataTable testId="backoffice-rates-table">
            <thead>
              <tr>
                <Th>Meter key</Th>
                <Th>Provider</Th>
                <Th>Display rate</Th>
                <Th>Raw unit cost</Th>
                <Th>Source</Th>
                <Th>Last synced</Th>
                <Th />
              </tr>
            </thead>
            <tbody>
              {rates.map((rate) => (
                <Fragment key={rate.meter_key}>
                  <tr>
                    <Td className="font-mono text-xs">{rate.meter_key}</Td>
                    <Td>{rate.provider}</Td>
                    <Td className="tabular-nums">
                      {formatUsd(displayUnitRate(rate))} / {rate.display_unit}
                    </Td>
                    <Td className="font-mono text-xs tabular-nums">
                      {rate.raw_unit_cost_usd}
                    </Td>
                    <Td>{rate.source}</Td>
                    <Td className="text-xs text-muted-foreground">
                      {formatDateTime(rate.last_synced_at)}
                    </Td>
                    <Td className="text-right">
                      <Button
                        data-testid={`edit-rate-${rate.meter_key}`}
                        variant="ghost"
                        className="py-1 text-xs"
                        onClick={() => openEdit(rate)}
                      >
                        Edit
                      </Button>
                    </Td>
                  </tr>
                  {editingMeterKey === rate.meter_key ? (
                    <tr>
                      <Td colSpan={7}>
                        <div className="rounded-md border border-border bg-muted/50 p-4">
                          <p className="mb-3 text-sm font-medium">
                            Edit {rate.meter_key}
                          </p>
                          <div className="grid gap-3 md:grid-cols-2">
                            <div>
                              <FieldLabel>Raw unit cost (USD)</FieldLabel>
                              <TextInput
                                data-testid="rate-cost-input"
                                type="number"
                                step="any"
                                min="0"
                                value={rateCost}
                                onChange={(e) => setRateCost(e.target.value)}
                              />
                            </div>
                            <div>
                              <FieldLabel>Reason (required)</FieldLabel>
                              <TextInput
                                data-testid="rate-reason-input"
                                value={rateReason}
                                onChange={(e) => setRateReason(e.target.value)}
                              />
                            </div>
                          </div>
                          <div className="mt-3 flex gap-2">
                            <Button
                              data-testid="save-rate-btn"
                              disabled={
                                patchRate.isPending ||
                                !reasonValid(rateReason) ||
                                rateCost === ''
                              }
                              onClick={() => {
                                const cost = Number(rateCost)
                                if (Number.isNaN(cost) || cost < 0) {
                                  onError('Enter a valid non-negative cost')
                                  return
                                }
                                patchRate.mutate({
                                  meter_key: rate.meter_key,
                                  raw_unit_cost_usd: cost,
                                  reason: rateReason.trim(),
                                })
                              }}
                            >
                              Save rate
                            </Button>
                            <Button
                              variant="ghost"
                              onClick={() => {
                                setEditingMeterKey(null)
                                setRateCost('')
                                setRateReason('')
                              }}
                            >
                              Cancel
                            </Button>
                          </div>
                        </div>
                      </Td>
                    </tr>
                  ) : null}
                </Fragment>
              ))}
            </tbody>
          </DataTable>
        )}
      </Card>
    </div>
  )
}

function TenantsTab({
  staffEmail,
  selectedTenantId,
  onSelectTenant,
  onError,
  onSuccess,
}: {
  staffEmail: string
  selectedTenantId: string | null
  onSelectTenant: (id: string | null) => void
  onError: (msg: string) => void
  onSuccess: (msg: string) => void
}) {
  const queryClient = useQueryClient()
  const [tenantMargin, setTenantMargin] = useState('')
  const [tenantMarginReason, setTenantMarginReason] = useState('')
  const [deltaTokens, setDeltaTokens] = useState('')
  const [adjustReason, setAdjustReason] = useState('')
  const [lifecycleReason, setLifecycleReason] = useState('')
  const [purgeConfirmed, setPurgeConfirmed] = useState(false)

  const tenantsQuery = useQuery({
    queryKey: ['backoffice', 'tenants'],
    queryFn: () =>
      apiFetch<{ tenants: TenantSummary[] }>('/v1/backoffice/tenants', staffEmail),
  })

  const detailQuery = useQuery({
    queryKey: ['backoffice', 'tenant', selectedTenantId],
    enabled: Boolean(selectedTenantId),
    queryFn: () =>
      apiFetch<TenantDetail>(
        `/v1/backoffice/tenants/${selectedTenantId}`,
        staffEmail,
      ),
  })

  const selected = detailQuery.data
  const selectedStatus = selected?.status ?? ''

  const invalidateTenantQueries = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'tenants'] })
    void queryClient.invalidateQueries({
      queryKey: ['backoffice', 'tenant', selectedTenantId],
    })
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'margins'] })
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'overview'] })
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit-log'] })
  }, [queryClient, selectedTenantId])

  const putTenantMargin = useMutation({
    mutationFn: (body: { margin_pct: number | null; reason: string }) =>
      apiFetch(`/v1/backoffice/tenants/${selectedTenantId}/margin`, staffEmail, {
        method: 'PUT',
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      invalidateTenantQueries()
      setTenantMarginReason('')
      onSuccess('Tenant margin override saved')
    },
    onError: (e: Error) => onError(e.message),
  })

  const adjustTokens = useMutation({
    mutationFn: (body: {
      delta_tokens: number
      reason: string
      description?: string
    }) =>
      apiFetch(`/v1/backoffice/tenants/${selectedTenantId}/adjust-tokens`, staffEmail, {
        method: 'POST',
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      invalidateTenantQueries()
      setDeltaTokens('')
      setAdjustReason('')
      onSuccess('Token balance adjusted')
    },
    onError: (e: Error) => onError(e.message),
  })

  const flagDeletion = useMutation({
    mutationFn: (reason: string) =>
      apiFetch(`/v1/backoffice/tenants/${selectedTenantId}/flag-deletion`, staffEmail, {
        method: 'POST',
        body: JSON.stringify({ reason, purge_days: 30 }),
      }),
    onSuccess: () => {
      invalidateTenantQueries()
      setLifecycleReason('')
      onSuccess('Tenant flagged for deletion (30d)')
    },
    onError: (e: Error) => onError(e.message),
  })

  const restoreTenant = useMutation({
    mutationFn: (reason: string) =>
      apiFetch(`/v1/backoffice/tenants/${selectedTenantId}/restore`, staffEmail, {
        method: 'POST',
        body: JSON.stringify({ reason }),
      }),
    onSuccess: () => {
      invalidateTenantQueries()
      setLifecycleReason('')
      onSuccess('Tenant restored')
    },
    onError: (e: Error) => onError(e.message),
  })

  const purgeTenant = useMutation({
    mutationFn: (reason: string) =>
      apiFetch(`/v1/backoffice/tenants/${selectedTenantId}/purge`, staffEmail, {
        method: 'POST',
        body: JSON.stringify({ reason }),
      }),
    onSuccess: () => {
      invalidateTenantQueries()
      setLifecycleReason('')
      setPurgeConfirmed(false)
      onSuccess('Tenant purged immediately')
    },
    onError: (e: Error) => onError(e.message),
  })

  const marginDisplay =
    tenantMargin !== ''
      ? tenantMargin
      : selected?.margin_pct != null
        ? String(selected.margin_pct)
        : ''

  return (
    <div className="space-y-6">
      <h1 className="text-lg font-semibold">Tenants &amp; Lifecycle</h1>

      {tenantsQuery.isLoading ? (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin" />
          Loading tenants…
        </div>
      ) : tenantsQuery.isError ? (
        <p className="text-sm text-destructive">
          {(tenantsQuery.error as Error).message}
        </p>
      ) : (
        <DataTable testId="backoffice-tenants-table">
          <thead>
            <tr>
              <Th>Slug</Th>
              <Th>Name</Th>
              <Th>Status</Th>
              <Th className="text-right">Token balance</Th>
              <Th className="text-right">Effective margin</Th>
              <Th className="text-right">Earned revenue</Th>
              <Th className="text-right">COGS</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {(tenantsQuery.data?.tenants ?? []).map((t) => (
              <tr
                key={t.tenant_id}
                className={cn(
                  selectedTenantId === t.tenant_id && 'bg-muted/40',
                )}
              >
                <Td className="font-mono text-xs">{t.slug}</Td>
                <Td>{t.name}</Td>
                <Td>
                  <StatusBadge status={t.status} />
                </Td>
                <Td className="text-right tabular-nums">
                  {formatNumber(t.token_balance, 0)}
                </Td>
                <Td className="text-right tabular-nums">
                  {formatPct(t.effective_margin_pct)}
                </Td>
                <Td className="text-right tabular-nums">
                  {formatUsd(t.total_earned_revenue_usd)}
                </Td>
                <Td className="text-right tabular-nums">
                  {formatUsd(t.total_metered_cogs_usd)}
                </Td>
                <Td className="text-right">
                  <Button
                    data-testid={`select-tenant-${t.slug}`}
                    variant={selectedTenantId === t.tenant_id ? 'primary' : 'ghost'}
                    className="py-1 text-xs"
                    onClick={() => {
                      onSelectTenant(t.tenant_id)
                      setTenantMargin('')
                      setTenantMarginReason('')
                      setDeltaTokens('')
                      setAdjustReason('')
                      setLifecycleReason('')
                      setPurgeConfirmed(false)
                    }}
                  >
                    Select
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}

      {selectedTenantId ? (
        <Card title="Selected tenant detail & controls">
          <div data-testid="backoffice-tenant-detail" className="space-y-6">
            {detailQuery.isLoading ? (
              <div className="flex items-center gap-2 text-sm text-muted-foreground">
                <Loader2 className="size-4 animate-spin" />
                Loading tenant detail…
              </div>
            ) : detailQuery.isError || !selected ? (
              <p className="text-sm text-destructive">
                {(detailQuery.error as Error)?.message || 'Tenant not found'}
              </p>
            ) : (
              <>
                <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                  <div>
                    <p className="text-xs text-muted-foreground">Slug</p>
                    <p className="font-mono text-sm">{selected.slug}</p>
                  </div>
                  <div>
                    <p className="text-xs text-muted-foreground">Status</p>
                    <StatusBadge status={selected.status} />
                  </div>
                  <div>
                    <p className="text-xs text-muted-foreground">Token balance</p>
                    <p className="text-sm font-semibold tabular-nums">
                      {formatNumber(selected.token_balance, 0)}
                    </p>
                  </div>
                  <div>
                    <p className="text-xs text-muted-foreground">Effective margin</p>
                    <p className="text-sm font-semibold tabular-nums">
                      {formatPct(selected.effective_margin_pct)}
                    </p>
                  </div>
                </div>

                <section className="rounded-md border border-border p-4">
                  <h3 className="mb-3 text-sm font-semibold">Per-tenant margin override</h3>
                  <p className="mb-3 text-xs text-muted-foreground">
                    Leave blank and save with reason to clear override (inherits global default).
                  </p>
                  <div className="grid gap-3 md:grid-cols-2">
                    <div>
                      <FieldLabel>Margin % (blank clears)</FieldLabel>
                      <TextInput
                        data-testid="tenant-margin-input"
                        type="number"
                        step="0.1"
                        value={marginDisplay}
                        placeholder="Inherit global"
                        onChange={(e) => setTenantMargin(e.target.value)}
                      />
                    </div>
                    <div>
                      <FieldLabel>Reason (required)</FieldLabel>
                      <TextInput
                        data-testid="tenant-margin-reason-input"
                        value={tenantMarginReason}
                        onChange={(e) => setTenantMarginReason(e.target.value)}
                      />
                    </div>
                  </div>
                  <div className="mt-3 flex flex-wrap gap-2">
                    <Button
                      data-testid="save-tenant-margin-btn"
                      disabled={
                        putTenantMargin.isPending || !reasonValid(tenantMarginReason)
                      }
                      onClick={() => {
                        const trimmed = tenantMargin.trim()
                        const margin_pct =
                          trimmed === '' ? null : Number(trimmed)
                        if (trimmed !== '' && Number.isNaN(margin_pct)) {
                          onError('Invalid margin value')
                          return
                        }
                        putTenantMargin.mutate({
                          margin_pct,
                          reason: tenantMarginReason.trim(),
                        })
                      }}
                    >
                      Save override
                    </Button>
                    <Button
                      data-testid="clear-tenant-margin-btn"
                      variant="secondary"
                      disabled={
                        putTenantMargin.isPending || !reasonValid(tenantMarginReason)
                      }
                      onClick={() => {
                        putTenantMargin.mutate({
                          margin_pct: null,
                          reason: tenantMarginReason.trim(),
                        })
                        setTenantMargin('')
                      }}
                    >
                      Clear override
                    </Button>
                  </div>
                </section>

                <section className="rounded-md border border-border p-4">
                  <h3 className="mb-3 text-sm font-semibold">
                    Manual AIOrg token adjustment
                  </h3>
                  <div className="grid gap-3 md:grid-cols-2">
                    <div>
                      <FieldLabel>Delta tokens (+ grant / − debit)</FieldLabel>
                      <TextInput
                        data-testid="adjust-tokens-input"
                        type="number"
                        step="1"
                        value={deltaTokens}
                        onChange={(e) => setDeltaTokens(e.target.value)}
                      />
                    </div>
                    <div>
                      <FieldLabel>Reason (required)</FieldLabel>
                      <TextInput
                        data-testid="adjust-tokens-reason-input"
                        value={adjustReason}
                        onChange={(e) => setAdjustReason(e.target.value)}
                      />
                    </div>
                  </div>
                  <Button
                    className="mt-3"
                    data-testid="apply-adjust-tokens-btn"
                    disabled={
                      adjustTokens.isPending ||
                      !reasonValid(adjustReason) ||
                      deltaTokens === ''
                    }
                    onClick={() => {
                      const delta = Number(deltaTokens)
                      if (Number.isNaN(delta) || delta === 0) {
                        onError('Enter a non-zero delta')
                        return
                      }
                      adjustTokens.mutate({
                        delta_tokens: delta,
                        reason: adjustReason.trim(),
                      })
                    }}
                  >
                    Apply adjustment
                  </Button>
                </section>

                <section className="rounded-md border border-border p-4">
                  <h3 className="mb-3 text-sm font-semibold">Tenant lifecycle controls</h3>
                  <FieldLabel>Reason (required for lifecycle actions)</FieldLabel>
                  <TextInput
                    data-testid="lifecycle-reason-input"
                    className="mb-3"
                    value={lifecycleReason}
                    onChange={(e) => setLifecycleReason(e.target.value)}
                  />
                  <div className="flex flex-wrap gap-2">
                    {selectedStatus === 'active' ? (
                      <Button
                        data-testid="flag-deletion-btn"
                        variant="secondary"
                        disabled={
                          flagDeletion.isPending || !reasonValid(lifecycleReason)
                        }
                        onClick={() =>
                          flagDeletion.mutate(lifecycleReason.trim())
                        }
                      >
                        Flag for deletion (30d)
                      </Button>
                    ) : null}
                    {selectedStatus === 'flagged_for_deletion' ? (
                      <Button
                        data-testid="restore-tenant-btn"
                        variant="secondary"
                        disabled={
                          restoreTenant.isPending || !reasonValid(lifecycleReason)
                        }
                        onClick={() =>
                          restoreTenant.mutate(lifecycleReason.trim())
                        }
                      >
                        Restore tenant
                      </Button>
                    ) : null}
                    {selectedStatus !== 'purged' ? (
                      <div className="flex w-full flex-col gap-2 sm:w-auto">
                        <label className="flex items-center gap-2 text-xs text-muted-foreground">
                          <input
                            type="checkbox"
                            checked={purgeConfirmed}
                            onChange={(e) => setPurgeConfirmed(e.target.checked)}
                            className="size-4 rounded border-border"
                          />
                          I understand this permanently purges tenant data
                        </label>
                        <Button
                          data-testid="purge-tenant-btn"
                          variant="destructive"
                          disabled={
                            purgeTenant.isPending ||
                            !reasonValid(lifecycleReason) ||
                            !purgeConfirmed
                          }
                          onClick={() =>
                            purgeTenant.mutate(lifecycleReason.trim())
                          }
                        >
                          Immediate purge
                        </Button>
                      </div>
                    ) : null}
                  </div>
                  {selected.flagged_for_deletion_at ? (
                    <p className="mt-2 text-xs text-muted-foreground">
                      Flagged {formatDateTime(selected.flagged_for_deletion_at)}
                      {selected.purge_scheduled_at
                        ? ` · purge scheduled ${formatDateTime(selected.purge_scheduled_at)}`
                        : ''}
                    </p>
                  ) : null}
                </section>
              </>
            )}
          </div>
        </Card>
      ) : (
        <p className="text-sm text-muted-foreground">
          Select a tenant to manage margin, tokens, and lifecycle.
        </p>
      )}
    </div>
  )
}

function AuditTab({ staffEmail }: { staffEmail: string }) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set())

  const { data, isLoading, isError, error } = useQuery({
    queryKey: ['backoffice', 'audit-log'],
    queryFn: () =>
      apiFetch<{ entries: AuditEntry[] }>(
        '/v1/backoffice/audit-log?limit=100',
        staffEmail,
      ),
  })

  const toggle = (id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="size-4 animate-spin" />
        Loading audit log…
      </div>
    )
  }

  if (isError || !data) {
    return (
      <p className="text-sm text-destructive">
        {(error as Error)?.message || 'Failed to load audit log'}
      </p>
    )
  }

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">Audit log</h1>
      <DataTable testId="backoffice-audit-table">
        <thead>
          <tr>
            <Th />
            <Th>Timestamp</Th>
            <Th>Actor</Th>
            <Th>Action</Th>
            <Th>Target</Th>
            <Th>Reason</Th>
          </tr>
        </thead>
        <tbody>
          {data.entries.map((entry) => {
            const isOpen = expanded.has(entry.id)
            const target =
              entry.target_tenant_id ||
              entry.resource_id ||
              '—'
            return (
              <Fragment key={entry.id}>
                <tr>
                  <Td className="w-8">
                    <button
                      type="button"
                      className="rounded p-1 text-muted-foreground hover:bg-muted"
                      onClick={() => toggle(entry.id)}
                      aria-expanded={isOpen}
                    >
                      {isOpen ? (
                        <ChevronDown className="size-4" />
                      ) : (
                        <ChevronRight className="size-4" />
                      )}
                    </button>
                  </Td>
                  <Td className="whitespace-nowrap text-xs text-muted-foreground">
                    {formatDateTime(entry.created_at)}
                  </Td>
                  <Td className="font-mono text-xs">{entry.actor_id}</Td>
                  <Td>
                    <ActionBadge action={entry.action} />
                  </Td>
                  <Td className="max-w-xs truncate font-mono text-xs" title={target}>
                    {target}
                  </Td>
                  <Td className="max-w-xs truncate text-xs" title={entry.reason ?? ''}>
                    {entry.reason || '—'}
                  </Td>
                </tr>
                {isOpen ? (
                  <tr>
                    <Td colSpan={6}>
                      <div className="grid gap-4 p-2 md:grid-cols-2">
                        <div>
                          <p className="mb-1 text-xs font-semibold text-muted-foreground">
                            Before
                          </p>
                          <JsonBlock value={entry.before_state} />
                        </div>
                        <div>
                          <p className="mb-1 text-xs font-semibold text-muted-foreground">
                            After
                          </p>
                          <JsonBlock value={entry.after_state} />
                        </div>
                      </div>
                    </Td>
                  </tr>
                ) : null}
              </Fragment>
            )
          })}
        </tbody>
      </DataTable>
    </div>
  )
}

const TABS: { id: TabId; label: string; testId: string; icon: typeof DollarSign }[] = [
  {
    id: 'overview',
    label: 'P&L, Usage & AWS Cost',
    testId: 'backoffice-tab-overview',
    icon: DollarSign,
  },
  {
    id: 'rates',
    label: 'Rates & Margin',
    testId: 'backoffice-tab-rates',
    icon: Building2,
  },
  {
    id: 'tenants',
    label: 'Tenants & Lifecycle',
    testId: 'backoffice-tab-tenants',
    icon: Users,
  },
  {
    id: 'audit',
    label: 'Audit Log',
    testId: 'backoffice-tab-audit',
    icon: ClipboardList,
  },
]

export default function App() {
  const staffEmail = defaultStaffEmail
  const [tab, setTab] = useState<TabId>('overview')
  const [periodDays, setPeriodDays] = useState<7 | 30 | 90>(30)
  const [selectedTenantId, setSelectedTenantId] = useState<string | null>(null)
  const [banner, setBanner] = useState<StatusBanner>(null)

  const meQuery = useQuery({
    queryKey: ['backoffice', 'me'],
    queryFn: () => apiFetch<MeResponse>('/v1/backoffice/me', staffEmail),
  })

  const showSuccess = useCallback((message: string) => {
    setBanner({ kind: 'success', message })
  }, [])

  const showError = useCallback((message: string) => {
    setBanner({ kind: 'error', message })
  }, [])

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      <header className="border-b border-border bg-card">
        <div className="flex flex-wrap items-center justify-between gap-4 px-4 py-3">
          <div>
            <h1 className="text-base font-semibold">Ception Labs Backoffice</h1>
            <p className="text-xs text-muted-foreground">AIOrg operator console</p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <PeriodSelector periodDays={periodDays} onChange={setPeriodDays} />
            <div className="rounded-md border border-border bg-muted px-3 py-2 text-sm">
              {meQuery.isLoading ? (
                <span className="text-muted-foreground">Loading staff…</span>
              ) : meQuery.isError ? (
                <span className="text-destructive">Staff auth failed</span>
              ) : (
                <span>
                  <span className="font-medium text-foreground">
                    {meQuery.data?.display_name}
                  </span>
                  <span className="text-muted-foreground">
                    {' '}
                    · {meQuery.data?.email}
                  </span>
                </span>
              )}
            </div>
          </div>
        </div>
        {banner ? (
          <div
            data-testid="backoffice-status-banner"
            className={cn(
              'flex items-start gap-2 border-t border-border px-4 py-2 text-sm',
              banner.kind === 'success' && 'bg-status-succeeded/10 text-foreground',
              banner.kind === 'error' && 'bg-destructive/10 text-destructive',
            )}
          >
            {banner.kind === 'error' ? (
              <AlertCircle className="mt-0.5 size-4 shrink-0" />
            ) : null}
            <p className="flex-1">{banner.message}</p>
            <button
              type="button"
              className="text-xs text-muted-foreground underline"
              onClick={() => setBanner(null)}
            >
              Dismiss
            </button>
          </div>
        ) : null}
      </header>

      <div className="flex flex-1 overflow-hidden">
        <nav
          className="flex w-full flex-col gap-1 border-b border-border bg-sidebar p-2 sm:w-56 sm:border-b-0 sm:border-r sm:border-sidebar-border"
          aria-label="Backoffice sections"
        >
          {TABS.map((item) => {
            const Icon = item.icon
            const active = tab === item.id
            return (
              <button
                key={item.id}
                type="button"
                data-testid={item.testId}
                onClick={() => setTab(item.id)}
                className={cn(
                  'flex items-center gap-2 rounded-md px-3 py-2 text-left text-sm font-medium transition-colors',
                  active
                    ? 'bg-sidebar-accent text-sidebar-accent-foreground'
                    : 'text-sidebar-foreground hover:bg-sidebar-accent/60',
                )}
              >
                <Icon className="size-4 shrink-0" />
                {item.label}
              </button>
            )
          })}
        </nav>

        <main className="flex-1 overflow-y-auto p-4 sm:p-6">
          {tab === 'overview' ? (
            <OverviewTab
              staffEmail={staffEmail}
              periodDays={periodDays}
              onError={showError}
              onSuccess={showSuccess}
            />
          ) : null}
          {tab === 'rates' ? (
            <RatesTab
              staffEmail={staffEmail}
              onError={showError}
              onSuccess={showSuccess}
            />
          ) : null}
          {tab === 'tenants' ? (
            <TenantsTab
              staffEmail={staffEmail}
              selectedTenantId={selectedTenantId}
              onSelectTenant={setSelectedTenantId}
              onError={showError}
              onSuccess={showSuccess}
            />
          ) : null}
          {tab === 'audit' ? (
            <AuditTab staffEmail={staffEmail} />
          ) : null}
        </main>
      </div>
    </div>
  )
}

function PeriodSelector({
  periodDays,
  onChange,
}: {
  periodDays: 7 | 30 | 90
  onChange: (d: 7 | 30 | 90) => void
}) {
  const options: { label: string; value: 7 | 30 | 90 }[] = [
    { label: '7d', value: 7 },
    { label: '30d', value: 30 },
    { label: '90d', value: 90 },
  ]
  return (
    <div className="flex items-center gap-1 rounded-md border border-border bg-background p-1">
      {options.map((opt) => (
        <button
          key={opt.value}
          type="button"
          onClick={() => onChange(opt.value)}
          className={cn(
            'rounded px-3 py-1 text-xs font-medium',
            periodDays === opt.value
              ? 'bg-primary text-primary-foreground'
              : 'text-muted-foreground hover:bg-muted',
          )}
        >
          {opt.label}
        </button>
      ))}
    </div>
  )
}