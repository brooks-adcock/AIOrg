import { useQuery } from '@tanstack/react-query'
import {
  AlertCircle,
  Building2,
  ClipboardList,
  DollarSign,
  Loader2,
  Users,
} from 'lucide-react'
import { useCallback, useState } from 'react'

import { Button, Card } from './components/ui/primitives'
import {
  apiFetch,
  defaultStaffEmail,
  type MeResponse,
  type StatusBanner,
  type TabId,
} from './lib/api'
import { cn } from './lib/utils'
import { AuditTab } from './tabs/audit-tab'
import { OverviewTab } from './tabs/overview-tab'
import { RatesTab } from './tabs/rates-tab'
import { TenantsTab } from './tabs/tenants-tab'

const NAV_ITEMS: { id: TabId; label: string; icon: typeof DollarSign }[] = [
  { id: 'overview', label: 'Platform P&L', icon: DollarSign },
  { id: 'rates', label: 'Rates & Margins', icon: Building2 },
  { id: 'tenants', label: 'Tenants & Lifecycle', icon: Users },
  { id: 'audit', label: 'Audit Log', icon: ClipboardList },
]

export default function App() {
  const [activeTab, setActiveTab] = useState<TabId>('overview')
  const [days, setDays] = useState<number>(30)
  const [selectedTenantId, setSelectedTenantId] = useState<string | null>(null)
  const [banner, setBanner] = useState<StatusBanner>(null)

  const staffEmail = defaultStaffEmail

  const meQuery = useQuery({
    queryKey: ['backoffice', 'me', staffEmail],
    queryFn: () => apiFetch<MeResponse>('/v1/backoffice/me', staffEmail),
    retry: false,
  })

  const showBanner = useCallback((next: StatusBanner) => {
    setBanner(next)
  }, [])

  const inspectTenant = useCallback((tenantId: string) => {
    setSelectedTenantId(tenantId)
    setActiveTab('tenants')
  }, [])

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      <header className="sticky top-0 z-10 border-b border-border bg-background/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="flex items-center gap-3">
            <div className="flex h-8 w-8 items-center justify-center rounded-md bg-primary text-xs font-bold text-primary-foreground">
              CL
            </div>
            <div>
              <h1 className="text-sm font-semibold leading-tight">Ception Labs Backoffice</h1>
              <p className="text-xs text-muted-foreground">
                Internal pricing, COGS, margin &amp; tenant control plane
              </p>
            </div>
          </div>

          <div className="text-right text-xs">
            {meQuery.data ? (
              <>
                <div className="font-medium text-foreground">{meQuery.data.display_name}</div>
                <div className="text-muted-foreground">
                  {meQuery.data.email} · {meQuery.data.role}
                </div>
              </>
            ) : meQuery.isLoading ? (
              <span className="inline-flex items-center gap-1 text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Verifying staff session…
              </span>
            ) : (
              <span className="text-destructive">Unauthorized staff session</span>
            )}
          </div>
        </div>
      </header>

      <div className="mx-auto flex w-full max-w-7xl flex-1 flex-col gap-6 px-4 py-6 md:flex-row">
        <nav className="flex shrink-0 flex-row gap-1 overflow-x-auto md:w-52 md:flex-col">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon
            const active = activeTab === item.id
            return (
              <button
                key={item.id}
                type="button"
                data-testid={`backoffice-tab-${item.id}`}
                onClick={() => setActiveTab(item.id)}
                className={cn(
                  'flex items-center gap-2 rounded-md px-3 py-2 text-left text-sm font-medium whitespace-nowrap transition-colors',
                  active
                    ? 'bg-primary text-primary-foreground'
                    : 'text-muted-foreground hover:bg-accent hover:text-foreground',
                )}
              >
                <Icon className="h-4 w-4 shrink-0" />
                {item.label}
              </button>
            )
          })}
        </nav>

        <main className="min-w-0 flex-1 space-y-4">
          {banner ? (
            <div
              data-testid="backoffice-status-banner"
              className={cn(
                'flex items-center justify-between gap-3 rounded-md border px-3 py-2 text-sm',
                banner.kind === 'error'
                  ? 'border-destructive/40 bg-destructive/10 text-destructive'
                  : 'border-status-succeeded/40 bg-status-succeeded/15 text-foreground',
              )}
            >
              <span className="flex items-center gap-2">
                {banner.kind === 'error' ? <AlertCircle className="h-4 w-4 shrink-0" /> : null}
                {banner.message}
              </span>
              <Button type="button" variant="ghost" size="sm" onClick={() => setBanner(null)}>
                Dismiss
              </Button>
            </div>
          ) : null}

          {meQuery.isError ? (
            <Card className="p-6 text-sm text-destructive">
              Could not verify staff access: {meQuery.error.message}
            </Card>
          ) : (
            <>
              {activeTab === 'overview' ? (
                <OverviewTab
                  staffEmail={staffEmail}
                  days={days}
                  onChangeDays={setDays}
                  onInspectTenant={inspectTenant}
                />
              ) : null}
              {activeTab === 'rates' ? (
                <RatesTab
                  staffEmail={staffEmail}
                  onBanner={showBanner}
                  onInspectTenant={inspectTenant}
                />
              ) : null}
              {activeTab === 'tenants' ? (
                <TenantsTab
                  staffEmail={staffEmail}
                  selectedTenantId={selectedTenantId}
                  onSelectTenant={setSelectedTenantId}
                  onBanner={showBanner}
                />
              ) : null}
              {activeTab === 'audit' ? <AuditTab staffEmail={staffEmail} /> : null}
            </>
          )}
        </main>
      </div>
    </div>
  )
}
