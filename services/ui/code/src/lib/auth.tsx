import { Auth0Provider, useAuth0 } from '@auth0/auth0-react'
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { Loader2Icon } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { selectClassName } from '@/lib/api'
import { queryClient } from '@/lib/query-client'
import { cn } from '@/lib/utils'

const apiBase = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888').replace(
  /\/+$/,
  '',
)

const DEV_AUTH_STORAGE_KEY = 'aiorg.dev_auth'

export type AuthMode = 'dev_bypass' | 'auth0'

export type BlueprintOption = {
  slug: string
  name: string
  description?: string
}

export type AuthConfig = {
  auth_mode: AuthMode
  auth0_domain: string | null
  auth0_client_id: string | null
  auth0_audience: string | null
  allow_self_signup: boolean
  default_starter_tokens: number
  available_blueprints: BlueprintOption[]
}

export type DevPersona = {
  label: string
  user_id: string
  email: string
  group_slug: string
}

export type DevTenant = {
  id: string
  slug: string
  name: string
}

export type AuthMe = {
  authenticated: boolean
  needs_onboarding?: boolean
  auth_mode: AuthMode
  user_id?: string | null
  email?: string | null
  display_name?: string | null
  tenant_id?: string | null
  tenant_slug?: string | null
  tenant_name?: string | null
  auth0_org_id?: string | null
  is_tenant_admin?: boolean
  can_manage_secrets?: boolean
  group_slugs?: string[]
}

type DevAuthState = {
  signedOut: boolean
  tenantSlug: string
  userId: string
  email: string
  groupSlug: string
}

const DEFAULT_DEV_AUTH: DevAuthState = {
  signedOut: false,
  tenantSlug: 'dogfood',
  userId: 'dev-admin',
  email: 'dev-admin@dogfood.local',
  groupSlug: 'admins',
}

export const DEFAULT_DEV_PERSONAS: DevPersona[] = [
  {
    label: 'dev-admin (Admin)',
    user_id: 'dev-admin',
    email: 'dev-admin@dogfood.local',
    group_slug: 'admins',
  },
  {
    label: 'alice@dogfood.local (Sales)',
    user_id: 'dev-sales',
    email: 'alice@dogfood.local',
    group_slug: 'sales',
  },
  {
    label: 'bob@dogfood.local (Engineering)',
    user_id: 'dev-eng',
    email: 'bob@dogfood.local',
    group_slug: 'engineering',
  },
  {
    label: 'carol@dogfood.local (Read-Only)',
    user_id: 'dev-viewer',
    email: 'carol@dogfood.local',
    group_slug: 'viewers',
  },
]

function isDefaultDevAuth(s: DevAuthState): boolean {
  return (
    !s.signedOut &&
    s.tenantSlug === 'dogfood' &&
    s.userId === 'dev-admin' &&
    s.groupSlug === 'admins'
  )
}

function readDevAuthFromStorage(): DevAuthState {
  if (typeof window === 'undefined') return { ...DEFAULT_DEV_AUTH }
  try {
    const raw = window.localStorage.getItem(DEV_AUTH_STORAGE_KEY)
    if (!raw) return { ...DEFAULT_DEV_AUTH }
    const parsed = JSON.parse(raw) as Partial<DevAuthState>
    if (
      typeof parsed.signedOut === 'boolean' &&
      typeof parsed.tenantSlug === 'string' &&
      typeof parsed.userId === 'string' &&
      typeof parsed.email === 'string' &&
      typeof parsed.groupSlug === 'string'
    ) {
      return {
        signedOut: parsed.signedOut,
        tenantSlug: parsed.tenantSlug,
        userId: parsed.userId,
        email: parsed.email,
        groupSlug: parsed.groupSlug,
      }
    }
  } catch {
    // ignore corrupt storage
  }
  return { ...DEFAULT_DEV_AUTH }
}

function writeDevAuthToStorage(state: DevAuthState): void {
  window.localStorage.setItem(DEV_AUTH_STORAGE_KEY, JSON.stringify(state))
}

function resolveRequestUrl(input: RequestInfo | URL): string {
  if (typeof input === 'string') {
    return new URL(input, window.location.href).href
  }
  if (input instanceof URL) return input.href
  if (input instanceof Request) return input.url
  return String(input)
}

let activeMode: AuthMode =
  (import.meta.env.VITE_AUTH_MODE as AuthMode | undefined) || 'dev_bypass'
let activeDevState: DevAuthState = readDevAuthFromStorage()
let auth0TokenGetter: (() => Promise<string | undefined>) | null = null
let activeAuth0TenantSlug: string | null = null

const rawFetch = window.fetch.bind(window)
let fetchInterceptorInstalled = false

function shouldSkipAuthIntercept(url: string): boolean {
  if (!url.startsWith(apiBase)) return true
  try {
    const path = new URL(url).pathname.replace(/\/+$/, '')
    if (path.endsWith('/v1/auth/config') || path.endsWith('/v1/auth/dev-personas')) {
      return true
    }
  } catch {
    return true
  }
  return false
}

function mergeHeaders(
  input: RequestInfo | URL,
  init: RequestInit | undefined,
  patch: (headers: Headers) => void,
): Headers {
  const headers = new Headers(
    init?.headers ??
      (input instanceof Request ? input.headers : undefined),
  )
  patch(headers)
  return headers
}

if (!fetchInterceptorInstalled) {
  fetchInterceptorInstalled = true
  window.fetch = async (input, init) => {
    const url = resolveRequestUrl(input)
    if (shouldSkipAuthIntercept(url)) {
      return rawFetch(input, init)
    }

    if (activeMode === 'dev_bypass') {
      if (activeDevState.signedOut || isDefaultDevAuth(activeDevState)) {
        return rawFetch(input, init)
      }
      const headers = mergeHeaders(input, init, (h) => {
        if (!h.has('X-Tenant-Slug')) h.set('X-Tenant-Slug', activeDevState.tenantSlug)
        if (!h.has('X-Dev-User-Id')) h.set('X-Dev-User-Id', activeDevState.userId)
        if (!h.has('X-Dev-Group-Slug')) {
          h.set('X-Dev-Group-Slug', activeDevState.groupSlug)
        }
        if (!h.has('X-Dev-Email')) h.set('X-Dev-Email', activeDevState.email)
      })
      return rawFetch(input, { ...init, headers })
    }

    if (activeMode === 'auth0') {
      let headers = mergeHeaders(input, init, () => {})
      if (auth0TokenGetter && !headers.has('Authorization')) {
        try {
          const token = await auth0TokenGetter()
          if (token) {
            headers = new Headers(headers)
            headers.set('Authorization', `Bearer ${token}`)
          }
        } catch {
          // proceed without token
        }
      }
      if (activeAuth0TenantSlug && !headers.has('X-Tenant-Slug')) {
        headers = new Headers(headers)
        headers.set('X-Tenant-Slug', activeAuth0TenantSlug)
      }
      return rawFetch(input, { ...init, headers })
    }

    return rawFetch(input, init)
  }
}

function defaultAuthConfig(): AuthConfig {
  return {
    auth_mode: (import.meta.env.VITE_AUTH_MODE as AuthMode) || 'dev_bypass',
    auth0_domain: null,
    auth0_client_id: null,
    auth0_audience: null,
    allow_self_signup: false,
    default_starter_tokens: 1_000_000,
    available_blueprints: [{ slug: 'b2b_saas_default', name: 'B2B SaaS Default' }],
  }
}

function normalizeAuthConfig(data: Record<string, unknown>): AuthConfig {
  const defaults = defaultAuthConfig()
  const domain = typeof data.auth0_domain === 'string' ? data.auth0_domain.trim() : ''
  const clientId =
    typeof data.auth0_client_id === 'string' ? data.auth0_client_id.trim() : ''
  const audience =
    typeof data.auth0_audience === 'string' ? data.auth0_audience.trim() : ''
  const blueprints = Array.isArray(data.available_blueprints)
    ? (data.available_blueprints as BlueprintOption[])
    : defaults.available_blueprints
  return {
    auth_mode: (data.auth_mode as AuthMode) || defaults.auth_mode,
    auth0_domain: domain || null,
    auth0_client_id: clientId || null,
    auth0_audience: audience || null,
    allow_self_signup: Boolean(data.allow_self_signup),
    default_starter_tokens:
      typeof data.default_starter_tokens === 'number'
        ? data.default_starter_tokens
        : defaults.default_starter_tokens,
    available_blueprints: blueprints,
  }
}

function personaSignInLabel(persona: DevPersona): string {
  const roleMatch = persona.label.match(/\(([^)]+)\)\s*$/)
  const role = roleMatch?.[1] ?? persona.label
  return `Sign in as ${role} (${persona.user_id})`
}

function slugifyWorkspaceName(name: string): string {
  return name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 63)
}

type DevPersonasResponse = {
  tenants?: DevTenant[]
  personas?: Array<{
    label: string
    user_id: string
    email: string
    group_slug: string
  }>
}

type OnboardingTenantResponse = {
  slug: string
  auth0_org_id?: string
}

type AuthContextValue = {
  authMode: AuthMode
  config: AuthConfig
  me: AuthMe | null
  devPersonas: DevPersona[]
  devTenants: DevTenant[]
  activeTenantSlug: string
  activeUserId: string
  activeEmail: string
  activeGroupSlug: string
  isSignedOut: boolean
  authRevision: number
  allowSelfSignup: boolean
  selectPersona: (persona: DevPersona) => void
  selectTenant: (tenantSlug: string) => void
  signOut: () => void
  signInWithPersona: (persona: DevPersona) => void
  refreshDevPersonas: () => Promise<void>
  openNewWorkspace: () => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

function CenteredLoading({ label }: { label: string }) {
  return (
    <div
      className="flex min-h-dvh flex-col items-center justify-center gap-3 bg-background text-foreground"
      role="status"
    >
      <Loader2Icon className="size-8 animate-spin text-muted-foreground" />
      <p className="text-sm text-muted-foreground">{label}</p>
    </div>
  )
}

function NewWorkspaceDialog({
  open,
  onOpenChange,
  config,
  authMode,
  onCreatedDevTenant,
  onCreatedAuth0Org,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  config: AuthConfig
  authMode: AuthMode
  onCreatedDevTenant: (slug: string) => void
  onCreatedAuth0Org: (orgId: string) => void
}) {
  const [name, setName] = useState('')
  const [slug, setSlug] = useState('')
  const [slugEdited, setSlugEdited] = useState(false)
  const [blueprintSlug, setBlueprintSlug] = useState(
    config.available_blueprints[0]?.slug ?? 'b2b_saas_default',
  )
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!slugEdited) {
      setSlug(slugifyWorkspaceName(name))
    }
  }, [name, slugEdited])

  useEffect(() => {
    if (open) {
      setError(null)
      setSubmitting(false)
    }
  }, [open])

  async function handleSubmit(event: { preventDefault: () => void }) {
    event.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/onboarding/tenant`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: name.trim(),
          slug: slug.trim(),
          blueprint_slug: blueprintSlug,
        }),
      })
      if (!res.ok) {
        let message = `HTTP ${res.status}`
        try {
          const body = (await res.json()) as { detail?: string }
          if (body.detail) message = body.detail
        } catch {
          // ignore
        }
        throw new Error(message)
      }
      const data = (await res.json()) as OnboardingTenantResponse
      onOpenChange(false)
      setName('')
      setSlug('')
      setSlugEdited(false)
      if (authMode === 'auth0' && data.auth0_org_id) {
        onCreatedAuth0Org(data.auth0_org_id)
      } else if (data.slug) {
        onCreatedDevTenant(data.slug)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create workspace')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New Workspace</DialogTitle>
          <DialogDescription>
            Create a tenant workspace with the selected starter blueprint.
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(e) => void handleSubmit(e)}>
          <div className="space-y-2">
            <Label htmlFor="workspace-name">Workspace name</Label>
            <Input
              id="workspace-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              autoComplete="organization"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="workspace-slug">Slug</Label>
            <Input
              id="workspace-slug"
              value={slug}
              onChange={(e) => {
                setSlugEdited(true)
                setSlug(e.target.value)
              }}
              required
              pattern="[a-z0-9][a-z0-9-]{1,62}"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="workspace-blueprint">Blueprint</Label>
            <select
              id="workspace-blueprint"
              className={cn(selectClassName)}
              value={blueprintSlug}
              onChange={(e) => setBlueprintSlug(e.target.value)}
            >
              {config.available_blueprints.map((bp) => (
                <option key={bp.slug} value={bp.slug}>
                  {bp.name}
                </option>
              ))}
            </select>
          </div>
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={submitting}>
              {submitting ? 'Creating…' : 'Create workspace'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

function DevSignInCard({
  personas,
  onSignIn,
}: {
  personas: DevPersona[]
  onSignIn: (persona: DevPersona) => void
}) {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-background p-4">
      <Card className="w-full max-w-md" data-testid="local-signin-card">
        <CardHeader>
          <CardTitle>Local sign-in</CardTitle>
          <CardDescription>
            Choose a development persona to continue in dev bypass mode.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {personas.map((persona) => (
            <Button
              key={persona.user_id}
              type="button"
              variant="secondary"
              className="justify-start"
              data-testid={`signin-persona-${persona.user_id}`}
              onClick={() => onSignIn(persona)}
            >
              {personaSignInLabel(persona)}
            </Button>
          ))}
        </CardContent>
      </Card>
    </div>
  )
}

function Auth0SignInCard({ onSignIn }: { onSignIn: () => void }) {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-background p-4">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle>Sign in</CardTitle>
          <CardDescription>Sign in with your organization account to continue.</CardDescription>
        </CardHeader>
        <CardContent>
          <Button type="button" className="w-full" onClick={onSignIn}>
            Sign in
          </Button>
        </CardContent>
      </Card>
    </div>
  )
}

function AuthSession({
  children,
  authMode,
  config,
  isSignedOut,
  devState,
  setDevState,
  loginWithRedirect,
  logout,
}: {
  children: ReactNode
  authMode: AuthMode
  config: AuthConfig
  isSignedOut: boolean
  devState: DevAuthState
  setDevState: (state: DevAuthState) => void
  loginWithRedirect?: (options?: {
    authorizationParams?: { invitation?: string; organization?: string }
    appState?: { returnTo?: string }
  }) => Promise<void>
  logout?: (options?: { logoutParams?: { returnTo?: string } }) => Promise<void>
}) {
  const [authRevision, setAuthRevision] = useState(0)
  const [me, setMe] = useState<AuthMe | null>(null)
  const [devPersonas, setDevPersonas] = useState<DevPersona[]>(DEFAULT_DEV_PERSONAS)
  const [devTenants, setDevTenants] = useState<DevTenant[]>([])
  const [workspaceOpen, setWorkspaceOpen] = useState(false)
  const [auth0TenantSlug, setAuth0TenantSlug] = useState<string | null>(null)

  const bumpAuthRevision = useCallback(() => {
    setAuthRevision((n) => n + 1)
  }, [])

  const persistDevState = useCallback((next: DevAuthState) => {
    activeDevState = next
    setDevState(next)
    writeDevAuthToStorage(next)
  }, [setDevState])

  const refreshDevPersonas = useCallback(async () => {
    if (authMode !== 'dev_bypass') return
    try {
      const res = await rawFetch(`${apiBase}/v1/auth/dev-personas`)
      if (!res.ok) return
      const data = (await res.json()) as DevPersonasResponse
      if (Array.isArray(data.tenants)) setDevTenants(data.tenants)
      if (Array.isArray(data.personas) && data.personas.length > 0) {
        setDevPersonas(
          data.personas.map((p) => ({
            label: p.label,
            user_id: p.user_id,
            email: p.email,
            group_slug: p.group_slug,
          })),
        )
      }
    } catch {
      // keep defaults
    }
  }, [authMode])

  useEffect(() => {
    activeMode = authMode
  }, [authMode])

  useEffect(() => {
    if (authMode === 'dev_bypass') {
      activeDevState = devState
    }
  }, [authMode, devState])

  useEffect(() => {
    if (authMode === 'auth0') {
      activeAuth0TenantSlug = auth0TenantSlug
    }
  }, [authMode, auth0TenantSlug])

  useEffect(() => {
    if (authMode === 'dev_bypass') {
      void refreshDevPersonas()
    }
  }, [authMode, refreshDevPersonas, devState.tenantSlug, authRevision])

  useEffect(() => {
    const skipMe =
      (authMode === 'dev_bypass' && devState.signedOut) ||
      (authMode === 'auth0' && isSignedOut)
    if (skipMe) {
      setMe(null)
      return
    }

    let cancelled = false
    void (async () => {
      try {
        const res = await fetch(`${apiBase}/v1/auth/me`)
        if (cancelled) return
        if (!res.ok) {
          setMe({ authenticated: false, auth_mode: authMode })
          return
        }
        const data = (await res.json()) as Omit<AuthMe, 'authenticated'>
        if (cancelled) return
        const nextMe: AuthMe = { ...data, authenticated: true, auth_mode: data.auth_mode ?? authMode }
        setMe(nextMe)
        if (authMode === 'auth0' && nextMe.tenant_slug) {
          setAuth0TenantSlug(nextMe.tenant_slug)
        }
      } catch {
        if (!cancelled) setMe({ authenticated: false, auth_mode: authMode })
      }
    })()

    return () => {
      cancelled = true
    }
  }, [authMode, authRevision, devState.signedOut, isSignedOut])

  useEffect(() => {
    if (me?.needs_onboarding && config.allow_self_signup) {
      setWorkspaceOpen(true)
    }
  }, [me?.needs_onboarding, config.allow_self_signup])

  const selectPersona = useCallback(
    (persona: DevPersona) => {
      if (authMode !== 'dev_bypass') return
      const next: DevAuthState = {
        ...devState,
        signedOut: false,
        userId: persona.user_id,
        email: persona.email,
        groupSlug: persona.group_slug,
      }
      persistDevState(next)
      bumpAuthRevision()
      void queryClient.invalidateQueries()
    },
    [authMode, bumpAuthRevision, devState, persistDevState],
  )

  const selectTenant = useCallback(
    (tenantSlug: string) => {
      if (authMode === 'dev_bypass') {
        const next: DevAuthState = { ...devState, tenantSlug }
        persistDevState(next)
        bumpAuthRevision()
        void queryClient.invalidateQueries()
        return
      }
      setAuth0TenantSlug(tenantSlug)
      bumpAuthRevision()
      void queryClient.invalidateQueries()
    },
    [authMode, bumpAuthRevision, devState, persistDevState],
  )

  const signInWithPersona = useCallback(
    (persona: DevPersona) => {
      if (authMode !== 'dev_bypass') return
      const next: DevAuthState = {
        ...devState,
        signedOut: false,
        userId: persona.user_id,
        email: persona.email,
        groupSlug: persona.group_slug,
      }
      persistDevState(next)
      bumpAuthRevision()
      void queryClient.invalidateQueries()
    },
    [authMode, bumpAuthRevision, devState, persistDevState],
  )

  const signOut = useCallback(() => {
    if (authMode === 'dev_bypass') {
      const next: DevAuthState = { ...devState, signedOut: true }
      persistDevState(next)
      bumpAuthRevision()
      queryClient.clear()
      return
    }
    void logout?.({ logoutParams: { returnTo: window.location.origin } })
  }, [authMode, bumpAuthRevision, devState, logout, persistDevState])

  const openNewWorkspace = useCallback(() => {
    setWorkspaceOpen(true)
  }, [])

  const value = useMemo<AuthContextValue>(
    () => ({
      authMode,
      config,
      me,
      devPersonas,
      devTenants,
      activeTenantSlug:
        authMode === 'dev_bypass'
          ? devState.tenantSlug
          : auth0TenantSlug ?? me?.tenant_slug ?? 'dogfood',
      activeUserId: authMode === 'dev_bypass' ? devState.userId : me?.user_id ?? '',
      activeEmail: authMode === 'dev_bypass' ? devState.email : me?.email ?? '',
      activeGroupSlug:
        authMode === 'dev_bypass' ? devState.groupSlug : me?.group_slugs?.[0] ?? '',
      isSignedOut: authMode === 'dev_bypass' ? devState.signedOut : isSignedOut,
      authRevision,
      allowSelfSignup: config.allow_self_signup,
      selectPersona,
      selectTenant,
      signOut,
      signInWithPersona,
      refreshDevPersonas,
      openNewWorkspace,
    }),
    [
      authMode,
      authRevision,
      auth0TenantSlug,
      config,
      devPersonas,
      devState,
      devTenants,
      isSignedOut,
      me,
      openNewWorkspace,
      refreshDevPersonas,
      selectPersona,
      selectTenant,
      signInWithPersona,
      signOut,
    ],
  )

  const gate =
    authMode === 'dev_bypass' && devState.signedOut ? (
      <DevSignInCard personas={devPersonas} onSignIn={signInWithPersona} />
    ) : authMode === 'auth0' && isSignedOut ? (
      <Auth0SignInCard
        onSignIn={() => {
          void loginWithRedirect?.({
            appState: {
              returnTo: window.location.pathname + window.location.search,
            },
          })
        }}
      />
    ) : (
      children
    )

  return (
    <AuthContext.Provider value={value}>
      {gate}
      <NewWorkspaceDialog
        open={workspaceOpen}
        onOpenChange={setWorkspaceOpen}
        config={config}
        authMode={authMode}
        onCreatedDevTenant={(slug) => {
          void refreshDevPersonas().then(() => {
            selectTenant(slug)
          })
        }}
        onCreatedAuth0Org={(orgId) => {
          void loginWithRedirect?.({
            authorizationParams: { organization: orgId },
          })
        }}
      />
    </AuthContext.Provider>
  )
}

function Auth0Bridge({
  children,
  config,
  devState,
  setDevState,
}: {
  children: ReactNode
  config: AuthConfig
  devState: DevAuthState
  setDevState: (state: DevAuthState) => void
}) {
  const {
    isLoading,
    isAuthenticated,
    loginWithRedirect,
    getAccessTokenSilently,
    logout,
  } = useAuth0()
  const invitationHandled = useRef(false)
  const oauthRedirectHandled = useRef(false)

  useEffect(() => {
    auth0TokenGetter = async () => {
      const token = await getAccessTokenSilently()
      return token
    }
    return () => {
      auth0TokenGetter = null
    }
  }, [getAccessTokenSilently])

  useEffect(() => {
    if (isLoading || invitationHandled.current) return
    const sp = new URLSearchParams(window.location.search)
    const invitation = sp.get('invitation')
    const organization = sp.get('organization')
    if (invitation && organization) {
      invitationHandled.current = true
      void loginWithRedirect({
        authorizationParams: { invitation, organization },
        appState: { returnTo: window.location.pathname || '/' },
      })
    }
  }, [isLoading, loginWithRedirect])

  useEffect(() => {
    if (isLoading || isAuthenticated || oauthRedirectHandled.current) return
    const sp = new URLSearchParams(window.location.search)
    if (sp.get('oauth_authorize') === '1') {
      oauthRedirectHandled.current = true
      void loginWithRedirect({
        appState: {
          returnTo: window.location.pathname + window.location.search,
        },
      })
    }
  }, [isAuthenticated, isLoading, loginWithRedirect])

  if (isLoading) {
    return <CenteredLoading label="Loading authentication…" />
  }

  return (
    <AuthSession
      authMode="auth0"
      config={config}
      isSignedOut={!isAuthenticated}
      devState={devState}
      setDevState={setDevState}
      loginWithRedirect={loginWithRedirect}
      logout={logout}
    >
      {children}
    </AuthSession>
  )
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [config, setConfig] = useState<AuthConfig | null>(null)
  const [devState, setDevState] = useState<DevAuthState>(() => readDevAuthFromStorage())

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const res = await rawFetch(`${apiBase}/v1/auth/config`)
        if (!res.ok) {
          if (!cancelled) setConfig(defaultAuthConfig())
          return
        }
        const data = (await res.json()) as Record<string, unknown>
        if (!cancelled) setConfig(normalizeAuthConfig(data))
      } catch {
        if (!cancelled) setConfig(defaultAuthConfig())
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  if (!config) {
    return <CenteredLoading label="Loading…" />
  }

  const useAuth0Provider =
    config.auth_mode === 'auth0' && config.auth0_domain && config.auth0_client_id

  if (useAuth0Provider) {
    return (
      <Auth0Provider
        domain={config.auth0_domain!}
        clientId={config.auth0_client_id!}
        authorizationParams={{
          redirect_uri: window.location.origin,
          audience: config.auth0_audience || undefined,
        }}
        onRedirectCallback={(appState) => {
          const returnTo =
            typeof appState?.returnTo === 'string' ? appState.returnTo : null
          if (returnTo) window.history.replaceState({}, '', returnTo)
        }}
      >
        <Auth0Bridge config={config} devState={devState} setDevState={setDevState}>
          {children}
        </Auth0Bridge>
      </Auth0Provider>
    )
  }

  return (
    <AuthSession authMode="dev_bypass" config={config} isSignedOut={false} devState={devState} setDevState={setDevState}>
      {children}
    </AuthSession>
  )
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth must be used within AuthProvider')
  }
  return ctx
}