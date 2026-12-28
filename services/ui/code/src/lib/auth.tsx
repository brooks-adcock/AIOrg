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

import {
  Auth0SignInCard,
  CenteredLoading,
  DevSignInCard,
} from '@/components/auth/auth-screens'
import {
  NewWorkspaceDialog,
  type BlueprintOption,
} from '@/components/auth/new-workspace-dialog'
import { apiBase } from '@/lib/api'
import {
  configureAuthFetch,
  rawFetch,
  type AuthMode,
} from '@/lib/auth-fetch'
import {
  DEFAULT_DEV_PERSONAS,
  readDevAuthFromStorage,
  writeDevAuthToStorage,
  type DevAuthState,
  type DevPersona,
  type DevTenant,
} from '@/lib/dev-auth'
import { queryClient } from '@/lib/query-client'

export type { AuthMode, BlueprintOption, DevPersona, DevTenant }
export { DEFAULT_DEV_PERSONAS }

export type AuthConfig = {
  auth_mode: AuthMode
  auth0_domain: string | null
  auth0_client_id: string | null
  auth0_audience: string | null
  allow_self_signup: boolean
  default_starter_tokens: number
  available_blueprints: BlueprintOption[]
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
  is_admin?: boolean
  is_tenant_admin?: boolean
  can_manage_secrets?: boolean
  group_slugs?: string[]
}

type DevPersonasResponse = {
  tenants?: DevTenant[]
  personas?: DevPersona[]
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

  // Synchronize fetch interceptor before any child useEffect fires.
  configureAuthFetch({
    mode: authMode,
    ...(authMode === 'dev_bypass' ? { devState } : { auth0TenantSlug }),
  })

  const bumpAuthRevision = useCallback(() => {
    setAuthRevision((n) => n + 1)
  }, [])

  const persistDevState = useCallback(
    (next: DevAuthState) => {
      configureAuthFetch({ devState: next })
      setDevState(next)
      writeDevAuthToStorage(next)
    },
    [setDevState],
  )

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
            role: p.role,
          })),
        )
      }
    } catch {
      // keep defaults
    }
  }, [authMode])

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
        const nextMe: AuthMe = {
          ...data,
          authenticated: true,
          auth_mode: data.auth_mode ?? authMode,
        }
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
        persistDevState({ ...devState, tenantSlug })
        bumpAuthRevision()
        void queryClient.invalidateQueries()
        return
      }
      configureAuthFetch({ auth0TenantSlug: tenantSlug })
      setAuth0TenantSlug(tenantSlug)
      bumpAuthRevision()
      void queryClient.invalidateQueries()
    },
    [authMode, bumpAuthRevision, devState, persistDevState],
  )

  const signOut = useCallback(() => {
    if (authMode === 'dev_bypass') {
      persistDevState({ ...devState, signedOut: true })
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
      signInWithPersona: selectPersona,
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
      signOut,
    ],
  )

  const gate =
    authMode === 'dev_bypass' && devState.signedOut ? (
      <DevSignInCard personas={devPersonas} onSignIn={selectPersona} />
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
        availableBlueprints={config.available_blueprints}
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

  // Register synchronously before rendering AuthSession so its initial
  // /v1/auth/me request already has an Authorization bearer token.
  configureAuthFetch({
    mode: 'auth0',
    auth0TokenGetter: async () => getAccessTokenSilently(),
  })

  useEffect(() => {
    return () => {
      configureAuthFetch({ auth0TokenGetter: null })
    }
  }, [])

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
    <AuthSession
      authMode="dev_bypass"
      config={config}
      isSignedOut={false}
      devState={devState}
      setDevState={setDevState}
    >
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
