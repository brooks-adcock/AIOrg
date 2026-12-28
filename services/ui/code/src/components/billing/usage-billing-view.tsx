import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCwIcon } from 'lucide-react'
import { toast } from 'sonner'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { cn } from '@/lib/utils'

import {
  CATALOG_PACK_ORDER,
  createCheckoutSession,
  createPortalSession,
  createSetupSession,
  fetchBillingOverview,
  formatAiorgTokens,
  packNameById,
  patchBillingSettings,
  queryErrorMessage,
  type BillingPeriodDays,
  type TokenPack,
} from './billing-api'
import { BillingLedgerTable } from './billing-ledger-table'
import { BillingPacksSection } from './billing-packs-section'
import { BillingSettingsCard } from './billing-settings-card'
import { BillingUsageSection } from './billing-usage-section'

export function UsageBillingView() {
  const queryClient = useQueryClient()
  const [periodDays, setPeriodDays] = useState<BillingPeriodDays>(30)
  const [busyKey, setBusyKey] = useState<string | null>(null)

  const billingQuery = useQuery({
    queryKey: ['billing', periodDays],
    queryFn: () => fetchBillingOverview(periodDays),
  })

  const data = billingQuery.data
  const isAdmin = data?.is_admin ?? false

  const catalogPacks = useMemo(() => {
    const rawPacks = data?.packs?.catalog ?? []
    const byId = new Map(rawPacks.map((p) => [p.pack_id, p]))
    return CATALOG_PACK_ORDER.map((id) => byId.get(id)).filter((p): p is TokenPack => p != null)
  }, [data?.packs])

  function openStripeTab(url: string, label: string) {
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

  async function handleBuyPack(packId: string, customAmountUsd?: number) {
    await runBillingAction(`checkout-${packId}`, async () => {
      const { url } = await createCheckoutSession(packId, customAmountUsd)
      openStripeTab(url, 'Checkout started')
    })
  }

  async function handleSetupSession() {
    await runBillingAction('setup', async () => {
      const { url } = await createSetupSession()
      openStripeTab(url, 'Card setup started')
    })
  }

  async function handlePortalSession() {
    await runBillingAction('portal', async () => {
      const { url } = await createPortalSession()
      openStripeTab(url, 'Stripe portal opened')
    })
  }

  async function handleSaveSettings(body: Record<string, unknown>) {
    await runBillingAction(
      'settings',
      async () => {
        await patchBillingSettings(body)
        await queryClient.invalidateQueries({ queryKey: ['billing'] })
      },
      'Billing settings saved',
    )
  }

  const controlsDisabled = !isAdmin || busyKey != null
  const settingsKey = data
    ? [
        data.billing.auto_reload_enabled,
        data.billing.auto_reload_threshold_tokens,
        data.billing.auto_reload_pack_id,
        data.billing.billing_email ?? '',
        data.billing.monthly_token_budget ?? '',
      ].join('|')
    : 'empty'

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
                  Last {data.usage_summary.period_days} days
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
                    onClick={() => void handleSetupSession()}
                  >
                    Save Card
                  </Button>
                  <Button
                    data-testid="billing-portal-btn"
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={controlsDisabled}
                    onClick={() => void handlePortalSession()}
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
                      <p>Below {formatAiorgTokens(data.billing.auto_reload_threshold_tokens)}</p>
                      <p>Pack: {packNameById(catalogPacks, data.billing.auto_reload_pack_id)}</p>
                    </>
                  ) : (
                    <p>Turn on in settings to avoid balance outages.</p>
                  )}
                </CardContent>
              </Card>
            </div>

            <BillingPacksSection
              catalogPacks={catalogPacks}
              customLimits={data.packs.custom_limits}
              isAdmin={isAdmin}
              controlsDisabled={controlsDisabled}
              onBuyPack={handleBuyPack}
            />

            <BillingSettingsCard
              key={settingsKey}
              billing={data.billing}
              catalogPacks={catalogPacks}
              isAdmin={isAdmin}
              controlsDisabled={controlsDisabled}
              onSave={handleSaveSettings}
            />

            <BillingUsageSection usage={data.usage_summary} />

            <BillingLedgerTable entries={data.ledger} />
          </>
        ) : null}
      </div>
    </ScrollArea>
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
