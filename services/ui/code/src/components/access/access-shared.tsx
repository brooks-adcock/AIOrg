import { useState } from 'react'
import { CheckIcon, CopyIcon } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { apiBase, parseApiError } from '@/lib/api'

export const tableHeadClass = 'border-b border-border text-left text-xs text-muted-foreground'
export const tableCellClass = 'border-b border-border py-2 align-top'

export type RbacUserRow = {
  user_id: string
  email?: string | null
  display_name?: string | null
  status?: string
  last_seen_at?: string | null
  groups: Array<{ id: string; slug: string; name: string; is_tenant_admin?: boolean }>
}

export type RbacInvitation = {
  id: string
  email: string
  group_ids: string[]
  groups?: Array<{ id: string; slug: string; name: string }>
  status: string
  invite_url?: string | null
  expires_at?: string | null
  created_at?: string | null
}

export type SsoStrategy = 'oidc' | 'samlp' | 'waad' | 'google-apps' | 'okta'

export type SsoConnection = {
  id: string
  auth0_connection_id: string
  name: string
  display_name: string
  strategy: SsoStrategy
  domains: string[]
  show_as_button: boolean
  assign_membership_on_login: boolean
  status: 'pending_setup' | 'active' | 'disabled' | string
  ticket_url?: string | null
  ticket_expires_at?: string | null
  created_at?: string | null
}

export const SSO_STRATEGY_LABEL: Record<SsoStrategy, string> = {
  oidc: 'OIDC',
  samlp: 'SAML',
  okta: 'Okta',
  waad: 'Microsoft Entra ID',
  'google-apps': 'Google Workspace',
}

export function queryErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

export async function fetchRbacUsers(): Promise<RbacUserRow[]> {
  const res = await fetch(`${apiBase}/v1/rbac/users`)
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { users: RbacUserRow[] }
  return data.users ?? []
}

export async function fetchRbacInvitations(): Promise<RbacInvitation[]> {
  const res = await fetch(`${apiBase}/v1/rbac/invitations`)
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { invitations: RbacInvitation[] }
  return data.invitations ?? []
}

export async function fetchSsoConnections(): Promise<SsoConnection[]> {
  const res = await fetch(`${apiBase}/v1/rbac/sso-connections`)
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { connections: SsoConnection[] }
  return data.connections ?? []
}

export function CopyTextButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)

  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    } catch {
      setCopied(false)
    }
  }

  return (
    <Button type="button" size="sm" variant="outline" onClick={copy}>
      {copied ? <CheckIcon className="size-4" /> : <CopyIcon className="size-4" />}
      {copied ? 'Copied' : label}
    </Button>
  )
}
