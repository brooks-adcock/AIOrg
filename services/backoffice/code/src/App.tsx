import { useAuth0, Auth0Provider } from '@auth0/auth0-react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  Building2,
  ClipboardList,
  DollarSign,
  Loader2,
  Users,
} from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { Button, Card } from './components/ui/primitives'
import {
  apiFetch,
  defaultStaffEmail,
  setBackofficeTokenGetter,
  type MeResponse,
  type StatusBanner,
  type TabId,
} from './lib/api'
import { cn } from './lib/utils'
import { AuditTab } from './tabs/audit-tab'
import { OverviewTab } from './tabs/overview-tab'
import { RatesTab } from './tabs/rates-tab'
import { TenantsTab } from './tabs/tenants-tab'

const backofficeAuthMode = (import.meta.env.VITE_BACKOFFICE_AUTH_MODE || 'dev_bypass') as
  | 'dev_bypass'
  | 'auth0'

const STAFF_EMAIL_OPTIONS = [
  { value: 'brooks@ceptionlabs.ai', label: 'Admin Staff' },
  { value: 'ops@ceptionlabs.ai', label: 'Ops Staff' },
] as const
const STAFF_STORAGE_KEY = 'aiorg.backoffice_staff'
const SIGNED_OUT_STORAGE_KEY = 'aiorg.backoffice_signed_out'

const NAV_ITEMS: { id: TabId; label: string; icon: typeof DollarSign }[] = [
  { id: 'overview', label: 'Platform P&L', icon: DollarSign },
  { id: 'rates', label: 'Rates & Margins', icon: Building2 },
  { id: 'tenants', label: 'Tenants & Lifecycle', icon: Users },
  { id: 'audit', label: 'Audit Log', icon: ClipboardList },
]

export default function App() {
  const auth0Domain = import.meta.env.VITE_BACKOFFICE_AUTH0_DOMAIN
  const auth0ClientId = import.meta.env.VITE_BACKOFFICE_AUTH0_CLIENT_ID

  if (backofficeAuthMode === 'auth0' && auth0Domain && auth0ClientId) {
    return (
      <Auth0Provider
        domain={auth0Domain}
        clientId={auth0ClientId}
        authorizationParams={{
          redirect_uri: window.location.origin,
          audience: import.meta.env.VITE_BACKOFFICE_AUTH0_AUDIENCE || 'aiorg-backoffice',
        }}
      >
        <Auth0BackofficeGate />
      </Auth0Provider>
    )
  }

  return <DevBypassApp />
}

function Auth0BackofficeGate() {
  const { isLoading, isAuthenticated, user, getAccessTokenSilently, loginWithRedirect, logout } =
    useAuth0()

  useEffect(() => {
    if (!isAuthenticated) {
      setBackofficeTokenGetter(null)
      return
    }
    setBackofficeTokenGetter(async () => (await getAccessTokenSilently()) || '')
    return () => setBackofficeTokenGetter(null)
  }, [isAuthenticated, getAccessTokenSilently])

  if (isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background text-foreground">
        <span className="inline-flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading Auth0 session…
        </span>
      </div>
    )
  }

  if (!isAuthenticated) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background px-4">
        <Card className="w-full max-w-sm p-6">
          <h1 className="text-sm font-semibold text-foreground">Ception Labs Backoffice</h1>
          <p className="mt-1 text-xs text-muted-foreground">Sign in with your staff Auth0 account.</p>
          <Button type="button" className="mt-4 w-full" onClick={() => void loginWithRedirect()}>
            Sign in with Auth0
          </Button>
        </Card>
      </div>
    )
  }

  return (
    <BackofficeShell
      staffEmail={user?.email || defaultStaffEmail}
      isAuth0
      onSignOut={() => logout({ logoutParams: { returnTo: window.location.origin } })}
    />
  )
}

function DevBypassApp() {
  const [staffEmail, setStaffEmail] = useState(
    () => localStorage.getItem(STAFF_STORAGE_KEY) || defaultStaffEmail,
  )
  const [signedOut, setSignedOut] = useState(
    () => localStorage.getItem(SIGNED_OUT_STORAGE_KEY) === 'true',
  )

  const signInAs = (email: string) => {
    localStorage.setItem(STAFF_STORAGE_KEY, email)
    localStorage.setItem(SIGNED_OUT_STORAGE_KEY, 'false')
    setStaffEmail(email)
    setSignedOut(false)
  }

  if (signedOut) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background px-4">
        <Card className="w-full max-w-sm p-6" data-testid="backoffice-local-signin-card">
          <h1 className="text-sm font-semibold text-foreground">Ception Labs Backoffice</h1>
          <p className="mt-1 text-xs text-muted-foreground">
            Local dev bypass — choose a staff identity.
          </p>
          <div className="mt-4 flex flex-col gap-2">
            {STAFF_EMAIL_OPTIONS.map((opt) => (
              <Button
                key={opt.value}
                type="button"
                variant="secondary"
                onClick={() => signInAs(opt.value)}
              >
                {opt.label}
              </Button>
            ))}
          </div>
        </Card>
      </div>
    )
  }

  return (
    <BackofficeShell
      staffEmail={staffEmail}
      onStaffEmailChange={setStaffEmail}
      onSignOut={() => {
        localStorage.setItem(SIGNED_OUT_STORAGE_KEY, 'true')
        setSignedOut(true)
      }}
    />
  )
}

function BackofficeShell({
  staffEmail,
  isAuth0 = false,
  onStaffEmailChange,
  onSignOut,
}: {
  staffEmail: string
  isAuth0?: boolean
  onStaffEmailChange?: (email: string) => void
  onSignOut?: () => void
}) {
  const queryClient = useQueryClient()
  const [activeTab, setActiveTab] = useState<TabId>('overview')
  const [days, setDays] = useState<number>(30)
  const [selectedTenantId, setSelectedTenantId] = useState<string | null>(null)
  const [banner, setBanner] = useState<StatusBanner>(null)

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

  const handleStaffSwitch = (email: string) => {
    localStorage.setItem(STAFF_STORAGE_KEY, email)
    onStaffEmailChange?.(email)
    void queryClient.invalidateQueries({ queryKey: ['backoffice'] })
  }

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

          {isAuth0 ? (
            <div className="flex flex-wrap items-center gap-3 text-xs">
              {meQuery.data ? (
                <div className="text-right">
                  <div className="font-medium text-foreground">{meQuery.data.display_name}</div>
                  <div className="text-muted-foreground">
                    {meQuery.data.email} · {meQuery.data.role}
                  </div>
                </div>
              ) : meQuery.isLoading ? (
                <span className="inline-flex items-center gap-1 text-muted-foreground">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Verifying staff session…
                </span>
              ) : (
                <span className="text-destructive">Unauthorized staff session</span>
              )}
              {onSignOut ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid="backoffice-sign-out-btn"
                  onClick={onSignOut}
                >
                  Sign Out
                </Button>
              ) : null}
            </div>
          ) : (
            <div
              className="flex flex-wrap items-center gap-3 text-xs"
              data-testid="backoffice-staff-switcher"
            >
              <label className="flex items-center gap-2 text-muted-foreground">
                <span className="font-medium text-foreground">Staff</span>
                <select
                  className="rounded-md border border-input bg-background px-2 py-1 text-xs text-foreground"
                  value={staffEmail}
                  onChange={(e) => handleStaffSwitch(e.target.value)}
                >
                  {STAFF_EMAIL_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
              {meQuery.data ? (
                <div className="text-right">
                  <div className="font-medium text-foreground">{meQuery.data.display_name}</div>
                  <div className="text-muted-foreground">
                    {meQuery.data.email} · {meQuery.data.role}
                  </div>
                </div>
              ) : meQuery.isLoading ? (
                <span className="inline-flex items-center gap-1 text-muted-foreground">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  Verifying…
                </span>
              ) : (
                <span className="text-destructive">Unauthorized</span>
              )}
              {onSignOut ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid="backoffice-sign-out-btn"
                  onClick={onSignOut}
                >
                  Sign Out
                </Button>
              ) : null}
            </div>
          )}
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