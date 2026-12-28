const DEV_AUTH_STORAGE_KEY = 'aiorg.dev_auth'

export type DevPersona = {
  label: string
  user_id: string
  email: string
  group_slug: string
  role?: string
}

export type DevTenant = {
  id: string
  slug: string
  name: string
}

export type DevAuthState = {
  signedOut: boolean
  tenantSlug: string
  userId: string
  email: string
  groupSlug: string
}

export const DEFAULT_DEV_AUTH: DevAuthState = {
  signedOut: false,
  tenantSlug: 'dogfood',
  userId: 'dev-admin',
  email: 'dev-admin@dogfood.local',
  groupSlug: 'admins',
}

export const DEFAULT_DEV_PERSONAS: DevPersona[] = [
  {
    label: 'Admin (dev-admin)',
    user_id: 'dev-admin',
    email: 'dev-admin@dogfood.local',
    group_slug: 'admins',
    role: 'Admin',
  },
  {
    label: 'Alice — Sales',
    user_id: 'alice@dogfood.local',
    email: 'alice@dogfood.local',
    group_slug: 'sales',
    role: 'Sales',
  },
  {
    label: 'Bob — Engineering',
    user_id: 'bob@dogfood.local',
    email: 'bob@dogfood.local',
    group_slug: 'engineering',
    role: 'Engineering',
  },
  {
    label: 'Carol — Read-Only',
    user_id: 'carol@dogfood.local',
    email: 'carol@dogfood.local',
    group_slug: '',
    role: 'Read-Only',
  },
]

export function isDefaultDevAuth(state: DevAuthState): boolean {
  return (
    !state.signedOut &&
    state.tenantSlug === 'dogfood' &&
    state.userId === 'dev-admin' &&
    state.groupSlug === 'admins'
  )
}

export function readDevAuthFromStorage(): DevAuthState {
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

export function writeDevAuthToStorage(state: DevAuthState): void {
  window.localStorage.setItem(DEV_AUTH_STORAGE_KEY, JSON.stringify(state))
}

export function personaSignInLabel(persona: DevPersona): string {
  if (persona.role) {
    return `Sign in as ${persona.role} (${persona.user_id})`
  }
  const dashParts = persona.label.split('—')
  if (dashParts.length > 1) {
    return `Sign in as ${dashParts[dashParts.length - 1].trim()} (${persona.user_id})`
  }
  const parenMatch = persona.label.match(/\(([^)]+)\)\s*$/)
  const role = parenMatch?.[1] ?? persona.label
  return `Sign in as ${role} (${persona.user_id})`
}
