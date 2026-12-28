import { useQuery } from '@tanstack/react-query'
import { Loader2, RefreshCw } from 'lucide-react'

import {
  Button,
  Card,
  CardHeader,
  KpiCard,
  StatusBadge,
  TableShell,
  Td,
  Th,
} from '../components/ui/primitives'
import { apiFetch, type OverviewResponse } from '../lib/api'
import { formatNumber, formatPct, formatUsd } from '../lib/format'
import { cn } from '../lib/utils'

const PERIOD_OPTIONS = [7, 30, 90] as const

export function OverviewTab({
  staffEmail,
  days,
  onChangeDays,
  onInspectTenant,
}: {
  staffEmail: string
  days: number
  onChangeDays: (days: number) => void
  onInspectTenant: (tenantId: string) => void
}) {
  const query = useQuery({
    queryKey: ['backoffice', 'overview', staffEmail, days],
    queryFn: () => apiFetch<OverviewResponse>(`/v1/backoffice/overview?days=${days}`, staffEmail),
  })

  if (query.isLoading) {
    return (
      <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" />
        Loading platform P&amp;L overview…
      </div>
    )
  }

  if (query.isError || !query.data) {
    return (
      <Card className="p-4 text-sm text-destructive">
        Failed to load overview: {query.error?.message || 'Unknown error'}
      </Card>
    )
  }

  const data = query.data
  const aws = data.aws_billing

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-foreground">Platform P&amp;L Overview</h2>
          <p className="text-xs text-muted-foreground">
            Prepaid cashflow, earned revenue, metered COGS, and AWS infrastructure overhead.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-md border border-border bg-muted/40 p-0.5">
            {PERIOD_OPTIONS.map((opt) => (
              <button
                key={opt}
                type="button"
                data-testid={`period-${opt}d`}
                onClick={() => onChangeDays(opt)}
                className={cn(
                  'rounded px-2.5 py-1 text-xs font-medium transition-colors',
                  days === opt
                    ? 'bg-background text-foreground shadow-xs'
                    : 'text-muted-foreground hover:text-foreground',
                )}
              >
                {opt}d
              </button>
            ))}
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => void query.refetch()}
            disabled={query.isFetching}
          >
            <RefreshCw className={cn('h-3.5 w-3.5', query.isFetching && 'animate-spin')} />
            Refresh
          </Button>
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <KpiCard
          label="Prepaid Cash Collected"
          value={formatUsd(data.prepaid_cash_collected_usd)}
          sub={`Last ${data.period_days} days`}
        />
        <KpiCard
          label="Unearned Token Liability"
          value={formatUsd(data.unearned_token_liability_usd)}
          sub={`${formatNumber(data.unearned_token_liability_tokens, 0)} AIOrg Tokens outstanding`}
        />
        <KpiCard
          label="Earned Revenue"
          value={formatUsd(data.earned_revenue_usd)}
          sub={`${formatNumber(data.total_tokens_burned, 0)} tokens burned`}
        />
        <KpiCard
          label="Metered COGS"
          value={formatUsd(data.metered_cogs_usd)}
          sub={`Default margin ${formatPct(data.default_margin_pct)}`}
        />
        <KpiCard
          label="Realized Gross Profit"
          value={formatUsd(data.gross_profit_usd)}
          sub={`Gross margin ${formatPct(data.gross_margin_pct)}`}
        />
        <KpiCard
          label="AWS MTD Spend"
          value={formatUsd(aws.mtd_spend_usd)}
          sub={`Forecast ${formatUsd(aws.forecasted_month_end_usd)}`}
        />
        <KpiCard
          label="Unallocated AWS Overhead"
          value={formatUsd(data.unallocated_aws_overhead_usd)}
          sub={`Metered AWS COGS ${formatUsd(data.metered_aws_cogs_usd)}`}
        />
        <KpiCard
          label="Net Margin"
          value={formatUsd(data.net_margin_usd)}
          sub={`Net margin ${formatPct(data.net_margin_pct)}`}
        />
      </div>

      <Card data-testid="backoffice-aws-billing">
        <CardHeader
          title="AWS Infrastructure Spend"
          description={`Project=${aws.project_tag} · ${aws.budget_name} · ${formatUsd(aws.monthly_budget_usd)} / month`}
          action={
            <span className="rounded-full border border-border bg-muted px-2.5 py-0.5 text-xs font-medium text-muted-foreground">
              {aws.source}
            </span>
          }
        />
        <div className="space-y-4 p-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <div>
              <div className="text-xs text-muted-foreground">Month-to-date spend</div>
              <div className="mt-0.5 text-lg font-semibold">{formatUsd(aws.mtd_spend_usd)}</div>
            </div>
            <div>
              <div className="text-xs text-muted-foreground">Forecasted month-end</div>
              <div className="mt-0.5 text-lg font-semibold">
                {formatUsd(aws.forecasted_month_end_usd)}
              </div>
            </div>
            <div>
              <div className="text-xs text-muted-foreground">Budget utilization</div>
              <div className="mt-0.5 text-lg font-semibold">
                {formatPct(aws.budget_utilization_pct)}
              </div>
            </div>
          </div>

          {aws.note ? (
            <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
              {aws.note}
            </p>
          ) : null}

          <TableShell>
            <thead>
              <tr>
                <Th>AWS Service</Th>
                <Th className="text-right">MTD Spend</Th>
              </tr>
            </thead>
            <tbody>
              {aws.services.length === 0 ? (
                <tr>
                  <Td colSpan={2} className="text-muted-foreground">
                    No AWS service breakdown recorded.
                  </Td>
                </tr>
              ) : (
                aws.services.map((svc) => (
                  <tr key={svc.service}>
                    <Td className="font-medium">{svc.service}</Td>
                    <Td className="text-right tabular-nums">{formatUsd(svc.cost_usd)}</Td>
                  </tr>
                ))
              )}
            </tbody>
          </TableShell>
        </div>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="COGS by Source" description={`Last ${data.period_days} days`} />
          <TableShell>
            <thead>
              <tr>
                <Th>Source</Th>
                <Th className="text-right">Raw COGS</Th>
                <Th className="text-right">Earned Rev</Th>
                <Th className="text-right">AIOrg Tokens</Th>
              </tr>
            </thead>
            <tbody>
              {data.cogs_by_source.length === 0 ? (
                <tr>
                  <Td colSpan={4} className="text-muted-foreground">
                    No metered usage recorded in this period.
                  </Td>
                </tr>
              ) : (
                data.cogs_by_source.map((row) => (
                  <tr key={row.source_type ?? 'unknown'}>
                    <Td className="font-medium">{row.source_type ?? '—'}</Td>
                    <Td className="text-right tabular-nums">{formatUsd(row.raw_cost_usd)}</Td>
                    <Td className="text-right tabular-nums">{formatUsd(row.cost_usd)}</Td>
                    <Td className="text-right tabular-nums">{formatNumber(row.aiorg_tokens, 0)}</Td>
                  </tr>
                ))
              )}
            </tbody>
          </TableShell>
        </Card>

        <Card>
          <CardHeader title="COGS by Provider" description={`Last ${data.period_days} days`} />
          <TableShell>
            <thead>
              <tr>
                <Th>Provider</Th>
                <Th className="text-right">Raw COGS</Th>
                <Th className="text-right">Earned Rev</Th>
                <Th className="text-right">AIOrg Tokens</Th>
              </tr>
            </thead>
            <tbody>
              {data.cogs_by_provider.length === 0 ? (
                <tr>
                  <Td colSpan={4} className="text-muted-foreground">
                    No provider usage recorded in this period.
                  </Td>
                </tr>
              ) : (
                data.cogs_by_provider.map((row) => (
                  <tr key={row.provider ?? 'unknown'}>
                    <Td className="font-medium">{row.provider ?? '—'}</Td>
                    <Td className="text-right tabular-nums">{formatUsd(row.raw_cost_usd)}</Td>
                    <Td className="text-right tabular-nums">{formatUsd(row.cost_usd)}</Td>
                    <Td className="text-right tabular-nums">{formatNumber(row.aiorg_tokens, 0)}</Td>
                  </tr>
                ))
              )}
            </tbody>
          </TableShell>
        </Card>
      </div>

      <Card data-testid="backoffice-daily-pnl">
        <CardHeader
          title="Daily P&L Time Series"
          description={`Daily cash collected, earned revenue, COGS, and token burn (${data.period_days}d)`}
        />
        <TableShell>
          <thead>
            <tr>
              <Th>Day</Th>
              <Th className="text-right">Prepaid Cash</Th>
              <Th className="text-right">Earned Revenue</Th>
              <Th className="text-right">Metered COGS</Th>
              <Th className="text-right">Gross Profit</Th>
              <Th className="text-right">Tokens Burned</Th>
            </tr>
          </thead>
          <tbody>
            {data.daily_series.length === 0 ? (
              <tr>
                <Td colSpan={6} className="text-muted-foreground">
                  No daily activity recorded in this window.
                </Td>
              </tr>
            ) : (
              data.daily_series.map((row) => (
                <tr key={row.day}>
                  <Td className="font-mono text-xs">{row.day}</Td>
                  <Td className="text-right tabular-nums">
                    {formatUsd(row.prepaid_cash_collected_usd)}
                  </Td>
                  <Td className="text-right tabular-nums">{formatUsd(row.earned_revenue_usd)}</Td>
                  <Td className="text-right tabular-nums">{formatUsd(row.metered_cogs_usd)}</Td>
                  <Td className="text-right tabular-nums">
                    {formatUsd(row.earned_revenue_usd - row.metered_cogs_usd)}
                  </Td>
                  <Td className="text-right tabular-nums">{formatNumber(row.tokens_burned, 0)}</Td>
                </tr>
              ))
            )}
          </tbody>
        </TableShell>
      </Card>

      <Card data-testid="backoffice-period-tenants">
        <CardHeader
          title="Per-Tenant Period P&L"
          description={`Window activity by tenant (${data.period_days}d)`}
        />
        <TableShell>
          <thead>
            <tr>
              <Th>Tenant</Th>
              <Th>Status</Th>
              <Th className="text-right">Balance</Th>
              <Th className="text-right">Margin</Th>
              <Th className="text-right">Period Prepaid</Th>
              <Th className="text-right">Period Earned</Th>
              <Th className="text-right">Period COGS</Th>
              <Th className="text-right">Period Tokens</Th>
              <Th className="text-right">Action</Th>
            </tr>
          </thead>
          <tbody>
            {data.tenants.length === 0 ? (
              <tr>
                <Td colSpan={9} className="text-muted-foreground">
                  No tenants found.
                </Td>
              </tr>
            ) : (
              data.tenants.map((t) => (
                <tr key={t.tenant_id}>
                  <Td>
                    <div className="font-medium text-foreground">{t.name}</div>
                    <div className="font-mono text-xs text-muted-foreground">{t.slug}</div>
                  </Td>
                  <Td>
                    <StatusBadge status={t.status} />
                  </Td>
                  <Td className="text-right tabular-nums">{formatNumber(t.token_balance, 0)}</Td>
                  <Td className="text-right tabular-nums">{formatPct(t.effective_margin_pct)}</Td>
                  <Td className="text-right tabular-nums">{formatUsd(t.period_prepaid_usd)}</Td>
                  <Td className="text-right tabular-nums">
                    {formatUsd(t.period_earned_revenue_usd)}
                  </Td>
                  <Td className="text-right tabular-nums">
                    {formatUsd(t.period_metered_cogs_usd)}
                  </Td>
                  <Td className="text-right tabular-nums">
                    {formatNumber(t.period_aiorg_tokens, 0)}
                  </Td>
                  <Td className="text-right">
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => onInspectTenant(t.tenant_id)}
                    >
                      Inspect
                    </Button>
                  </Td>
                </tr>
              ))
            )}
          </tbody>
        </TableShell>
      </Card>
    </div>
  )
}
