import { useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import { formatUsdCents } from '@/components/crm/accounts-view'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { cn } from '@/lib/utils'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

type HealthBand = 'healthy' | 'watch' | 'at_risk' | 'unscored'

type PipelineForecastResponse = {
  totals: {
    open_pipeline_cents: number
    weighted_pipeline_cents: number
    open_deal_count: number
    slipped_deal_count: number
    blocked_deal_count: number
  }
  by_stage: Array<{
    stage: string
    deal_count: number
    open_pipeline_cents: number
    weighted_pipeline_cents: number
  }>
  by_period: Array<{
    period: string
    deal_count: number
    open_pipeline_cents: number
    weighted_pipeline_cents: number
  }>
  by_owner: Array<{
    owner: string
    deal_count: number
    open_pipeline_cents: number
    weighted_pipeline_cents: number
  }>
  slipped_deals: Array<{
    opportunity_context_id: string
    name: string
    account_name: string
    owner: string
    previous_close_date: string
    current_close_date: string
    slip_days: number
    amount_cents: number
  }>
  risk_callouts: Array<{
    opportunity_context_id: string
    name: string
    account_name: string
    stage: string
    amount_cents: number
    close_date: string
    blockers: string | string[]
    next_step: string
  }>
}

type RenewalBucketKey = 'overdue' | '0_30' | '31_60' | '61_90' | '90_plus' | 'unscheduled'

type UpcomingRenewalsResponse = {
  totals: {
    customer_count: number
    total_arr_cents: number
    renewing_90d_count: number
    renewing_90d_arr_cents: number
    expansion_pipeline_cents: number
  }
  buckets: Record<RenewalBucketKey, number>
  accounts: Array<{
    account_context_id: string
    name: string
    owner: string
    renewal_date: string | null
    days_until_renewal: number | null
    bucket: string
    arr_cents: number
    health_score: number | null
    relationship_status: string
    expansion_pipeline_cents: number
    expansion_opportunity_count: number
    linked_gaps_and_pains: Array<{ context_id: string; title: string; path: string }>
  }>
}

type RevenueImpactReportResponse = {
  totals: {
    source_count: number
    max_arr_at_risk_cents: number
    max_open_pipeline_cents: number
    max_weighted_pipeline_cents: number
  }
  items: Array<{
    source_context_id: string
    source_title: string
    source_path: string
    arr_at_risk_cents: number
    open_pipeline_cents: number
    weighted_pipeline_cents: number
    account_count: number
    opportunity_count: number
    account_ids: string[]
    opportunity_ids: string[]
  }>
}

type AccountHealthResponse = {
  totals: {
    account_count: number
    healthy_count: number
    watch_count: number
    at_risk_count: number
    unscored_count: number
    open_issue_count: number
  }
  accounts: Array<{
    account_context_id: string
    name: string
    lifecycle_stage: string
    owner: string
    arr_cents: number
    health_score: number | null
    health_band: HealthBand
    relationship_status: string
    open_issue_count: number
    next_step: string
    summary: string
  }>
}

type PricingInsightsResponse = {
  totals: {
    closed_deal_count: number
    won_deal_count: number
    lost_deal_count: number
    win_rate_pct: number | null
    avg_won_deal_cents: number
    avg_lost_deal_cents: number
    avg_open_deal_cents: number
    signal_count: number
  }
  by_stage: Array<{
    stage: string
    deal_count: number
    total_amount_cents: number
    avg_amount_cents: number
  }>
  signals: Array<{
    link_id: string
    source_context_id: string
    source_title: string
    entity_context_id: string
    entity_kind: string
    entity_name: string
    confidence: number | null
    note: string
    created_at: string
  }>
  guidance_context: { context_id: string; title: string; path: string } | null
}

const RENEWAL_BUCKET_LABEL: Record<RenewalBucketKey, string> = {
  overdue: 'Overdue',
  '0_30': '0–30 days',
  '31_60': '31–60 days',
  '61_90': '61–90 days',
  '90_plus': '90+ days',
  unscheduled: 'Unscheduled',
}

const HEALTH_BAND_LABEL: Record<HealthBand, string> = {
  healthy: 'Healthy',
  watch: 'Watch',
  at_risk: 'At risk',
  unscored: 'Unscored',
}

async function fetchReport<T>(path: string): Promise<T> {
  const res = await fetch(`${apiBase}${path}`)
  const data = (await res.json()) as T & { detail?: string }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
  return data
}

function queryErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

function formatDate(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

function formatPct(value: number | null): string {
  if (value == null || Number.isNaN(value)) return '—'
  return `${value.toFixed(1)}%`
}

function formatBlockers(blockers: string | string[]): string {
  if (Array.isArray(blockers)) return blockers.length ? blockers.join('; ') : '—'
  return blockers || '—'
}

function formatBucketStat(count: number | undefined): string {
  if (count == null) return '—'
  return `${count} ${count === 1 ? 'account' : 'accounts'}`
}

function ReportQueryState({
  loading,
  error,
  empty,
  emptyMessage,
  children,
}: {
  loading: boolean
  error: unknown
  empty: boolean
  emptyMessage: string
  children: ReactNode
}) {
  if (loading) return <ReportSkeleton />
  if (error) {
    return <p className="text-sm text-destructive">{queryErrorMessage(error)}</p>
  }
  if (empty) {
    return <p className="text-sm text-muted-foreground">{emptyMessage}</p>
  }
  return <>{children}</>
}

function ReportSkeleton() {
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <Card key={i} className="py-4">
            <CardHeader className="gap-2 px-4 py-0">
              <Skeleton className="h-3 w-24" />
              <Skeleton className="h-7 w-32" />
            </CardHeader>
          </Card>
        ))}
      </div>
      <Skeleton className="h-48 w-full" />
    </div>
  )
}

function KpiGrid({ items }: { items: Array<{ label: string; value: string }> }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {items.map((kpi) => (
        <Card key={kpi.label} className="py-4">
          <CardHeader className="gap-1 px-4 py-0">
            <CardDescription>{kpi.label}</CardDescription>
            <CardTitle className="text-xl tabular-nums">{kpi.value}</CardTitle>
          </CardHeader>
        </Card>
      ))}
    </div>
  )
}

function DataTable({
  columns,
  rows,
}: {
  columns: Array<{ key: string; label: string; align?: 'left' | 'right' }>
  rows: Array<Record<string, ReactNode>>
}) {
  if (rows.length === 0) return null
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-border bg-muted/40 text-left text-xs text-muted-foreground">
            {columns.map((col) => (
              <th
                key={col.key}
                className={cn(
                  'px-4 py-3 font-medium',
                  col.align === 'right' && 'text-right',
                )}
              >
                {col.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index} className="border-b border-border">
              {columns.map((col) => (
                <td
                  key={col.key}
                  className={cn(
                    'px-4 py-3',
                    col.align === 'right' && 'text-right tabular-nums',
                  )}
                >
                  {row[col.key]}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function SectionCard({
  title,
  description,
  children,
}: {
  title: string
  description?: string
  children: ReactNode
}) {
  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">{title}</CardTitle>
        {description ? <CardDescription>{description}</CardDescription> : null}
      </CardHeader>
      <CardContent className="p-0">{children}</CardContent>
    </Card>
  )
}

function HealthBandBadge({ band }: { band: HealthBand }) {
  const variant =
    band === 'at_risk' ? 'destructive' : band === 'watch' ? 'secondary' : 'outline'
  return <Badge variant={variant}>{HEALTH_BAND_LABEL[band]}</Badge>
}

function ConfidenceBadge({ confidence }: { confidence: number | null }) {
  if (confidence == null) {
    return <Badge variant="outline">Unknown</Badge>
  }
  const pct = confidence <= 1 ? confidence * 100 : confidence
  return <Badge variant="secondary">{pct.toFixed(0)}% conf.</Badge>
}

function PipelineForecastTab() {
  const query = useQuery({
    queryKey: ['reports', 'pipeline-forecast'],
    queryFn: () => fetchReport<PipelineForecastResponse>('/v1/reports/pipeline-forecast'),
  })

  const data = query.data
  const empty =
    !!data &&
    data.by_stage.length === 0 &&
    data.slipped_deals.length === 0 &&
    data.risk_callouts.length === 0 &&
    data.totals.open_deal_count === 0

  return (
    <ReportQueryState
      loading={query.isLoading}
      error={query.error}
      empty={empty}
      emptyMessage="No pipeline data available yet."
    >
      {data ? (
        <div className="space-y-6">
          <KpiGrid
            items={[
              { label: 'Open pipeline', value: formatUsdCents(data.totals.open_pipeline_cents) },
              {
                label: 'Weighted pipeline',
                value: formatUsdCents(data.totals.weighted_pipeline_cents),
              },
              { label: 'Open deals', value: String(data.totals.open_deal_count) },
              {
                label: 'Slipped / blocked',
                value: `${data.totals.slipped_deal_count} / ${data.totals.blocked_deal_count}`,
              },
            ]}
          />

          {data.by_stage.length > 0 ? (
            <SectionCard title="By stage" description="Deal count and pipeline by stage.">
              <DataTable
                columns={[
                  { key: 'stage', label: 'Stage' },
                  { key: 'deals', label: 'Deals', align: 'right' },
                  { key: 'open', label: 'Open pipeline', align: 'right' },
                  { key: 'weighted', label: 'Weighted', align: 'right' },
                ]}
                rows={data.by_stage.map((row) => ({
                  stage: row.stage,
                  deals: row.deal_count,
                  open: formatUsdCents(row.open_pipeline_cents),
                  weighted: formatUsdCents(row.weighted_pipeline_cents),
                }))}
              />
            </SectionCard>
          ) : null}

          {data.by_period.length > 0 ? (
            <SectionCard title="By close period" description="Expected closes by period.">
              <DataTable
                columns={[
                  { key: 'period', label: 'Period' },
                  { key: 'deals', label: 'Deals', align: 'right' },
                  { key: 'open', label: 'Open pipeline', align: 'right' },
                  { key: 'weighted', label: 'Weighted', align: 'right' },
                ]}
                rows={data.by_period.map((row) => ({
                  period: row.period,
                  deals: row.deal_count,
                  open: formatUsdCents(row.open_pipeline_cents),
                  weighted: formatUsdCents(row.weighted_pipeline_cents),
                }))}
              />
            </SectionCard>
          ) : null}

          {data.by_owner.length > 0 ? (
            <SectionCard title="By owner" description="Pipeline ownership roll-up.">
              <DataTable
                columns={[
                  { key: 'owner', label: 'Owner' },
                  { key: 'deals', label: 'Deals', align: 'right' },
                  { key: 'open', label: 'Open pipeline', align: 'right' },
                  { key: 'weighted', label: 'Weighted', align: 'right' },
                ]}
                rows={data.by_owner.map((row) => ({
                  owner: row.owner || '—',
                  deals: row.deal_count,
                  open: formatUsdCents(row.open_pipeline_cents),
                  weighted: formatUsdCents(row.weighted_pipeline_cents),
                }))}
              />
            </SectionCard>
          ) : null}

          {data.slipped_deals.length > 0 ? (
            <SectionCard title="Slipped deals" description="Close dates pushed from prior forecast.">
              <DataTable
                columns={[
                  { key: 'deal', label: 'Deal' },
                  { key: 'account', label: 'Account' },
                  { key: 'owner', label: 'Owner' },
                  { key: 'prev', label: 'Previous close' },
                  { key: 'curr', label: 'Current close' },
                  { key: 'slip', label: 'Slip (days)', align: 'right' },
                  { key: 'amount', label: 'Amount', align: 'right' },
                ]}
                rows={data.slipped_deals.map((row) => ({
                  deal: row.name,
                  account: row.account_name,
                  owner: row.owner || '—',
                  prev: formatDate(row.previous_close_date),
                  curr: formatDate(row.current_close_date),
                  slip: row.slip_days,
                  amount: formatUsdCents(row.amount_cents),
                }))}
              />
            </SectionCard>
          ) : null}

          {data.risk_callouts.length > 0 ? (
            <SectionCard title="Risk callouts" description="Blocked or at-risk opportunities.">
              <DataTable
                columns={[
                  { key: 'deal', label: 'Deal' },
                  { key: 'account', label: 'Account' },
                  { key: 'stage', label: 'Stage' },
                  { key: 'close', label: 'Close' },
                  { key: 'amount', label: 'Amount', align: 'right' },
                  { key: 'blockers', label: 'Blockers' },
                  { key: 'next', label: 'Next step' },
                ]}
                rows={data.risk_callouts.map((row) => ({
                  deal: row.name,
                  account: row.account_name,
                  stage: row.stage,
                  close: formatDate(row.close_date),
                  amount: formatUsdCents(row.amount_cents),
                  blockers: formatBlockers(row.blockers),
                  next: row.next_step || '—',
                }))}
              />
            </SectionCard>
          ) : null}
        </div>
      ) : null}
    </ReportQueryState>
  )
}

function UpcomingRenewalsTab() {
  const query = useQuery({
    queryKey: ['reports', 'upcoming-renewals'],
    queryFn: () => fetchReport<UpcomingRenewalsResponse>('/v1/reports/upcoming-renewals'),
  })

  const data = query.data
  const empty = !!data && data.accounts.length === 0 && data.totals.customer_count === 0

  return (
    <ReportQueryState
      loading={query.isLoading}
      error={query.error}
      empty={empty}
      emptyMessage="No renewal data available yet."
    >
      {data ? (
        <div className="space-y-6">
          <KpiGrid
            items={[
              { label: 'Customers', value: String(data.totals.customer_count) },
              { label: 'Total ARR', value: formatUsdCents(data.totals.total_arr_cents) },
              {
                label: 'Renewing in 90d',
                value: `${data.totals.renewing_90d_count} · ${formatUsdCents(data.totals.renewing_90d_arr_cents)}`,
              },
              {
                label: 'Expansion pipeline',
                value: formatUsdCents(data.totals.expansion_pipeline_cents),
              },
            ]}
          />

          {data.buckets ? (
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {(Object.keys(RENEWAL_BUCKET_LABEL) as RenewalBucketKey[]).map((key) => (
                <Card key={key} className="py-4">
                  <CardHeader className="gap-1 px-4 py-0">
                    <CardDescription>{RENEWAL_BUCKET_LABEL[key]}</CardDescription>
                    <CardTitle className="text-lg tabular-nums">
                      {formatBucketStat(data.buckets[key])}
                    </CardTitle>
                  </CardHeader>
                </Card>
              ))}
            </div>
          ) : null}

          {data.accounts.length > 0 ? (
            <SectionCard title="Accounts" description={`${data.accounts.length} renewal rows.`}>
              <DataTable
                columns={[
                  { key: 'name', label: 'Account' },
                  { key: 'owner', label: 'Owner' },
                  { key: 'renewal', label: 'Renewal' },
                  { key: 'days', label: 'Days', align: 'right' },
                  { key: 'bucket', label: 'Bucket' },
                  { key: 'arr', label: 'ARR', align: 'right' },
                  { key: 'health', label: 'Health', align: 'right' },
                  { key: 'expansion', label: 'Expansion', align: 'right' },
                ]}
                rows={data.accounts.map((row) => ({
                  name: (
                    <div>
                      <div className="font-medium">{row.name}</div>
                      {row.linked_gaps_and_pains.length > 0 ? (
                        <div className="text-xs text-muted-foreground">
                          {row.linked_gaps_and_pains.length} linked gap
                          {row.linked_gaps_and_pains.length === 1 ? '' : 's'}
                        </div>
                      ) : null}
                    </div>
                  ),
                  owner: row.owner || '—',
                  renewal: formatDate(row.renewal_date),
                  days: row.days_until_renewal ?? '—',
                  bucket: row.bucket,
                  arr: formatUsdCents(row.arr_cents),
                  health: row.health_score ?? '—',
                  expansion: formatUsdCents(row.expansion_pipeline_cents),
                }))}
              />
            </SectionCard>
          ) : null}
        </div>
      ) : null}
    </ReportQueryState>
  )
}

function RevenueImpactTab() {
  const query = useQuery({
    queryKey: ['reports', 'revenue-impact'],
    queryFn: () => fetchReport<RevenueImpactReportResponse>('/v1/reports/revenue-impact'),
  })

  const data = query.data
  const empty = !!data && data.items.length === 0 && data.totals.source_count === 0

  return (
    <ReportQueryState
      loading={query.isLoading}
      error={query.error}
      empty={empty}
      emptyMessage="No revenue impact sources linked yet."
    >
      {data ? (
        <div className="space-y-6">
          <KpiGrid
            items={[
              { label: 'Sources', value: String(data.totals.source_count) },
              { label: 'Max ARR at risk', value: formatUsdCents(data.totals.max_arr_at_risk_cents) },
              {
                label: 'Max open pipeline',
                value: formatUsdCents(data.totals.max_open_pipeline_cents),
              },
              {
                label: 'Max weighted pipeline',
                value: formatUsdCents(data.totals.max_weighted_pipeline_cents),
              },
            ]}
          />

          {data.items.length > 0 ? (
            <div className="grid gap-3 md:grid-cols-2">
              {data.items.map((item) => (
                <Card key={item.source_context_id} className="py-4">
                  <CardHeader className="gap-2 px-4 py-0">
                    <CardTitle className="text-base leading-snug">{item.source_title}</CardTitle>
                    <CardDescription className="font-mono text-xs">{item.source_path}</CardDescription>
                  </CardHeader>
                  <CardContent className="space-y-3 px-4 pt-4">
                    <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                      <dt className="text-muted-foreground">ARR at risk</dt>
                      <dd className="text-right font-medium tabular-nums">
                        {formatUsdCents(item.arr_at_risk_cents)}
                      </dd>
                      <dt className="text-muted-foreground">Open pipeline</dt>
                      <dd className="text-right font-medium tabular-nums">
                        {formatUsdCents(item.open_pipeline_cents)}
                      </dd>
                      <dt className="text-muted-foreground">Weighted pipeline</dt>
                      <dd className="text-right font-medium tabular-nums">
                        {formatUsdCents(item.weighted_pipeline_cents)}
                      </dd>
                      <dt className="text-muted-foreground">Linked</dt>
                      <dd className="text-right font-medium tabular-nums">
                        {item.account_count} accts · {item.opportunity_count} opps
                      </dd>
                    </dl>
                  </CardContent>
                </Card>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </ReportQueryState>
  )
}

function AccountHealthTab() {
  const query = useQuery({
    queryKey: ['reports', 'account-health'],
    queryFn: () => fetchReport<AccountHealthResponse>('/v1/reports/account-health'),
  })

  const data = query.data
  const empty = !!data && data.accounts.length === 0 && data.totals.account_count === 0

  return (
    <ReportQueryState
      loading={query.isLoading}
      error={query.error}
      empty={empty}
      emptyMessage="No account health data available yet."
    >
      {data ? (
        <div className="space-y-6">
          <KpiGrid
            items={[
              { label: 'Accounts', value: String(data.totals.account_count) },
              { label: 'Healthy', value: String(data.totals.healthy_count) },
              { label: 'Watch / at risk', value: `${data.totals.watch_count} / ${data.totals.at_risk_count}` },
              {
                label: 'Open issues',
                value: String(data.totals.open_issue_count),
              },
            ]}
          />

          <p className="text-sm text-muted-foreground">
            Unscored accounts: {data.totals.unscored_count}
          </p>

          {data.accounts.length > 0 ? (
            <SectionCard title="Accounts" description="Health band and operational signals.">
              <DataTable
                columns={[
                  { key: 'name', label: 'Account' },
                  { key: 'stage', label: 'Lifecycle' },
                  { key: 'band', label: 'Health band' },
                  { key: 'score', label: 'Score', align: 'right' },
                  { key: 'arr', label: 'ARR', align: 'right' },
                  { key: 'issues', label: 'Issues', align: 'right' },
                  { key: 'relationship', label: 'Relationship' },
                  { key: 'next', label: 'Next step' },
                ]}
                rows={data.accounts.map((row) => ({
                  name: (
                    <div>
                      <div className="font-medium">{row.name}</div>
                      {row.summary ? (
                        <div className="line-clamp-2 text-xs text-muted-foreground">{row.summary}</div>
                      ) : null}
                    </div>
                  ),
                  stage: row.lifecycle_stage,
                  band: <HealthBandBadge band={row.health_band} />,
                  score: row.health_score ?? '—',
                  arr: formatUsdCents(row.arr_cents),
                  issues: row.open_issue_count,
                  relationship: row.relationship_status || '—',
                  next: row.next_step || '—',
                }))}
              />
            </SectionCard>
          ) : null}
        </div>
      ) : null}
    </ReportQueryState>
  )
}

function PricingInsightsTab() {
  const query = useQuery({
    queryKey: ['reports', 'pricing-insights'],
    queryFn: () => fetchReport<PricingInsightsResponse>('/v1/reports/pricing-insights'),
  })

  const data = query.data
  const empty =
    !!data &&
    data.signals.length === 0 &&
    data.by_stage.length === 0 &&
    data.totals.closed_deal_count === 0 &&
    data.totals.signal_count === 0

  return (
    <ReportQueryState
      loading={query.isLoading}
      error={query.error}
      empty={empty}
      emptyMessage="No pricing signals yet."
    >
      {data ? (
        <div className="space-y-6">
          <Card className="border-dashed">
            <CardHeader className="gap-1">
              <CardTitle className="text-base">Pricing &amp; Packaging guidance</CardTitle>
              <CardDescription>
                Evidence below informs deals; official Pricing &amp; Packaging guidance remains
                human-owned and is not auto-generated from this report.
              </CardDescription>
              {data.guidance_context ? (
                <p className="text-sm text-muted-foreground">
                  Linked context: {data.guidance_context.title}{' '}
                  <span className="font-mono text-xs">({data.guidance_context.path})</span>
                </p>
              ) : null}
            </CardHeader>
          </Card>

          <KpiGrid
            items={[
              {
                label: 'Win rate',
                value: formatPct(data.totals.win_rate_pct),
              },
              {
                label: 'Closed (won / lost)',
                value: `${data.totals.won_deal_count} / ${data.totals.lost_deal_count}`,
              },
              { label: 'Avg won deal', value: formatUsdCents(data.totals.avg_won_deal_cents) },
              { label: 'Signals', value: String(data.totals.signal_count) },
            ]}
          />

          <p className="text-sm text-muted-foreground">
            Avg lost: {formatUsdCents(data.totals.avg_lost_deal_cents)} · Avg open:{' '}
            {formatUsdCents(data.totals.avg_open_deal_cents)} · Closed deals:{' '}
            {data.totals.closed_deal_count}
          </p>

          {data.by_stage.length > 0 ? (
            <SectionCard title="By stage" description="Deal amounts by pipeline stage.">
              <DataTable
                columns={[
                  { key: 'stage', label: 'Stage' },
                  { key: 'deals', label: 'Deals', align: 'right' },
                  { key: 'total', label: 'Total amount', align: 'right' },
                  { key: 'avg', label: 'Avg amount', align: 'right' },
                ]}
                rows={data.by_stage.map((row) => ({
                  stage: row.stage,
                  deals: row.deal_count,
                  total: formatUsdCents(row.total_amount_cents),
                  avg: formatUsdCents(row.avg_amount_cents),
                }))}
              />
            </SectionCard>
          ) : null}

          {data.signals.length > 0 ? (
            <div className="space-y-3">
              <div>
                <h2 className="text-base font-semibold">Evidence signals</h2>
                <p className="text-sm text-muted-foreground">
                  Linked notes from contexts with confidence scores.
                </p>
              </div>
              <div className="grid gap-3">
                {data.signals.map((signal) => (
                  <Card key={signal.link_id} className="py-4">
                    <CardHeader className="gap-2 px-4 py-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <CardTitle className="text-base">{signal.entity_name}</CardTitle>
                        <ConfidenceBadge confidence={signal.confidence} />
                        <Badge variant="outline">{signal.entity_kind}</Badge>
                      </div>
                      <CardDescription>
                        {signal.source_title} · {formatDate(signal.created_at)}
                      </CardDescription>
                    </CardHeader>
                    <CardContent className="px-4 pt-3">
                      <p className="text-sm">{signal.note || '—'}</p>
                    </CardContent>
                  </Card>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}
    </ReportQueryState>
  )
}

export function ReportsView() {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <ScrollArea className="h-full">
        <div className="space-y-6 p-6">
          <div>
            <h1 className="text-lg font-semibold">Reports</h1>
            <p className="text-sm text-muted-foreground">
              Deterministic roll-ups from CRM and product contexts — pipeline, renewals, health, and
              pricing signals.
            </p>
          </div>

          <Tabs defaultValue="pipeline" className="gap-4">
            <TabsList className="h-auto w-full flex-wrap justify-start">
              <TabsTrigger value="pipeline">Pipeline Forecast</TabsTrigger>
              <TabsTrigger value="renewals">Upcoming Renewals</TabsTrigger>
              <TabsTrigger value="revenue">Revenue Impact</TabsTrigger>
              <TabsTrigger value="health">Account Health</TabsTrigger>
              <TabsTrigger value="pricing">Pricing Insights</TabsTrigger>
            </TabsList>

            <Separator />

            <TabsContent value="pipeline">
              <PipelineForecastTab />
            </TabsContent>
            <TabsContent value="renewals">
              <UpcomingRenewalsTab />
            </TabsContent>
            <TabsContent value="revenue">
              <RevenueImpactTab />
            </TabsContent>
            <TabsContent value="health">
              <AccountHealthTab />
            </TabsContent>
            <TabsContent value="pricing">
              <PricingInsightsTab />
            </TabsContent>
          </Tabs>
        </div>
      </ScrollArea>
    </div>
  )
}