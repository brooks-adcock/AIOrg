import { apiBase } from '@/lib/api'
import {
  isDefaultDevAuth,
  readDevAuthFromStorage,
  type DevAuthState,
} from '@/lib/dev-auth'

export type AuthMode = 'dev_bypass' | 'auth0'
export type Auth0TokenGetter = () => Promise<string | undefined>

let activeMode: AuthMode =
  (import.meta.env.VITE_AUTH_MODE as AuthMode | undefined) || 'dev_bypass'
let activeDevState: DevAuthState = readDevAuthFromStorage()
let auth0TokenGetter: Auth0TokenGetter | null = null
let activeAuth0TenantSlug: string | null = null

export const rawFetch = window.fetch.bind(window)
let fetchInterceptorInstalled = false

function resolveRequestUrl(input: RequestInfo | URL): string {
  if (typeof input === 'string') {
    return new URL(input, window.location.href).href
  }
  if (input instanceof URL) return input.href
  if (input instanceof Request) return input.url
  return String(input)
}

function shouldSkipAuthIntercept(url: string): boolean {
  if (!url.startsWith(apiBase)) return true
  try {
    const path = new URL(url).pathname.replace(/\/+$/, '')
    return path.endsWith('/v1/auth/config') || path.endsWith('/v1/auth/dev-personas')
  } catch {
    return true
  }
}

function mergeHeaders(
  input: RequestInfo | URL,
  init: RequestInit | undefined,
  patch: (headers: Headers) => void,
): Headers {
  const headers = new Headers(
    init?.headers ?? (input instanceof Request ? input.headers : undefined),
  )
  patch(headers)
  return headers
}

export function configureAuthFetch(next: {
  mode?: AuthMode
  devState?: DevAuthState
  auth0TokenGetter?: Auth0TokenGetter | null
  auth0TenantSlug?: string | null
}): void {
  if (next.mode !== undefined) activeMode = next.mode
  if (next.devState !== undefined) activeDevState = next.devState
  if (next.auth0TokenGetter !== undefined) auth0TokenGetter = next.auth0TokenGetter
  if (next.auth0TenantSlug !== undefined) activeAuth0TenantSlug = next.auth0TenantSlug
}

export function installAuthFetchInterceptor(): void {
  if (fetchInterceptorInstalled) return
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
      const headers = mergeHeaders(input, init, () => {})
      if (auth0TokenGetter && !headers.has('Authorization')) {
        try {
          const token = await auth0TokenGetter()
          if (token) {
            headers.set('Authorization', `Bearer ${token}`)
          }
        } catch {
          // proceed without token
        }
      }
      if (activeAuth0TenantSlug && !headers.has('X-Tenant-Slug')) {
        headers.set('X-Tenant-Slug', activeAuth0TenantSlug)
      }
      return rawFetch(input, { ...init, headers })
    }

    return rawFetch(input, init)
  }
}

installAuthFetchInterceptor()
