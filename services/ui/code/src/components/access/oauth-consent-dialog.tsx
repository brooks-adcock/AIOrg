import { useEffect, useMemo, useState } from 'react'
import { ExternalLinkIcon } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Separator } from '@/components/ui/separator'
import { cn } from '@/lib/utils'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

type OAuthScope = 'read_only' | 'read_write'

type OAuthQuery = {
  clientId: string
  redirectUri: string
  codeChallenge: string
  codeChallengeMethod: string
  scope: OAuthScope
  state: string | null
  noRedirect: boolean
}

type AuthorizeInfo = {
  client_id: string
  client_name: string
  mcp_policy: 'disabled' | 'read_only' | 'read_write'
  actor_id: string
  tenant_slug: string
  allowed_scopes: string[]
}

type AuthorizeResult = {
  approved: boolean
  redirect_url?: string
  scope?: string
}

const SCOPE_LABEL: Record<OAuthScope, string> = {
  read_only: 'Read-Only',
  read_write: 'Read & Write',
}

const MCP_POLICY_LABEL: Record<AuthorizeInfo['mcp_policy'], string> = {
  disabled: 'MCP Disabled',
  read_only: 'MCP Read-Only',
  read_write: 'MCP Read & Write',
}

function parseOAuthQuery(): OAuthQuery | null {
  const sp = new URLSearchParams(window.location.search)
  if (sp.get('oauth_authorize') !== '1') return null
  const clientId = sp.get('client_id')
  const redirectUri = sp.get('redirect_uri')
  if (!clientId || !redirectUri) return null

  const rawScope = sp.get('scope') || 'read_write'
  const scope: OAuthScope = rawScope === 'read_only' ? 'read_only' : 'read_write'

  return {
    clientId,
    redirectUri,
    codeChallenge: sp.get('code_challenge') || '',
    codeChallengeMethod: sp.get('code_challenge_method') || 'S256',
    scope,
    state: sp.get('state'),
    noRedirect: sp.get('no_redirect') === '1',
  }
}

const OAUTH_PARAM_KEYS = [
  'oauth_authorize',
  'client_id',
  'redirect_uri',
  'response_type',
  'code_challenge',
  'code_challenge_method',
  'scope',
  'state',
  'no_redirect',
] as const

function clearOAuthQueryParams() {
  const url = new URL(window.location.href)
  for (const key of OAUTH_PARAM_KEYS) {
    url.searchParams.delete(key)
  }
  const next = `${url.pathname}${url.search}${url.hash}`
  window.history.replaceState({}, '', next)
}

async function parseApiError(res: Response): Promise<string> {
  try {
    const data = (await res.json()) as { detail?: string }
    return data.detail || `HTTP ${res.status}`
  } catch {
    return `HTTP ${res.status}`
  }
}

function mcpPolicyBadgeVariant(
  policy: AuthorizeInfo['mcp_policy'],
): 'default' | 'secondary' | 'destructive' | 'outline' {
  if (policy === 'disabled') return 'destructive'
  if (policy === 'read_only') return 'outline'
  return 'default'
}

function OAuthConsentDialogBody({ query }: { query: OAuthQuery }) {
  const [open, setOpen] = useState(true)
  const [info, setInfo] = useState<AuthorizeInfo | null>(null)
  const [infoError, setInfoError] = useState<string | null>(null)
  const [loadingInfo, setLoadingInfo] = useState(true)
  const [selectedScope, setSelectedScope] = useState<OAuthScope>(query.scope)
  const [submitting, setSubmitting] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [approvedResult, setApprovedResult] = useState<{
    scope: string
    redirectUrl: string
  } | null>(null)

  useEffect(() => {
    let cancelled = false
    void (async () => {
      setLoadingInfo(true)
      setInfoError(null)
      try {
        const params = new URLSearchParams({
          client_id: query.clientId,
          redirect_uri: query.redirectUri,
        })
        const res = await fetch(`${apiBase}/v1/oauth/authorize-info?${params.toString()}`)
        if (!res.ok) {
          if (!cancelled) setInfoError(await parseApiError(res))
          return
        }
        const data = (await res.json()) as AuthorizeInfo
        if (cancelled) return
        setInfo(data)
        if (!data.allowed_scopes.includes('read_write')) {
          setSelectedScope('read_only')
        } else if (query.scope === 'read_only' || query.scope === 'read_write') {
          setSelectedScope(
            data.allowed_scopes.includes(query.scope) ? query.scope : 'read_write',
          )
        }
      } catch (err) {
        if (!cancelled) {
          setInfoError(err instanceof Error ? err.message : String(err))
        }
      } finally {
        if (!cancelled) setLoadingInfo(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [query])

  const mcpDisabled = info?.mcp_policy === 'disabled'
  const readWriteAllowed = Boolean(info?.allowed_scopes.includes('read_write'))

  async function postConsent(approved: boolean) {
    setSubmitting(true)
    setActionError(null)
    try {
      const res = await fetch(`${apiBase}/v1/oauth/authorize`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          client_id: query.clientId,
          redirect_uri: query.redirectUri,
          code_challenge: query.codeChallenge,
          code_challenge_method: query.codeChallengeMethod,
          scope: selectedScope,
          state: query.state || undefined,
          approved,
        }),
      })
      if (!res.ok) {
        setActionError(await parseApiError(res))
        return
      }
      const data = (await res.json()) as AuthorizeResult
      clearOAuthQueryParams()

      if (approved && data.approved === true) {
        const redirectUrl = data.redirect_url || ''
        const grantedScope = data.scope || selectedScope
        setApprovedResult({ scope: grantedScope, redirectUrl })
        if (!query.noRedirect && redirectUrl) {
          window.location.assign(redirectUrl)
        }
        return
      }

      if (!query.noRedirect && data.redirect_url) {
        window.location.assign(data.redirect_url)
        return
      }

      setOpen(false)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setSubmitting(false)
    }
  }

  function onOpenChange(next: boolean) {
    if (!next && !submitting) {
      clearOAuthQueryParams()
      setOpen(false)
    }
  }

  if (!open) return null

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" onPointerDownOutside={(e) => e.preventDefault()}>
        <DialogHeader>
          <DialogTitle>Authorize MCP access</DialogTitle>
          <DialogDescription>
            An application is requesting access to this organization via OAuth.
          </DialogDescription>
        </DialogHeader>

        {approvedResult ? (
          <div className="flex flex-col gap-3 py-2">
            <p className="text-sm font-medium text-foreground">Authorization approved</p>
            <p className="text-sm text-muted-foreground">
              Granted scope:{' '}
              <span className="text-foreground">
                {approvedResult.scope === 'read_write'
                  ? SCOPE_LABEL.read_write
                  : SCOPE_LABEL.read_only}
              </span>
            </p>
            {approvedResult.redirectUrl ? (
              <a
                href={approvedResult.redirectUrl}
                className="inline-flex items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
              >
                Continue to application
                <ExternalLinkIcon className="size-3.5" />
              </a>
            ) : null}
          </div>
        ) : loadingInfo ? (
          <p className="py-4 text-sm text-muted-foreground">Loading application details…</p>
        ) : infoError ? (
          <div
            className="rounded-md border border-destructive/50 bg-destructive/10 px-3 py-2 text-sm text-destructive"
            role="alert"
          >
            {infoError}
          </div>
        ) : info ? (
          <div className="flex flex-col gap-4">
            {mcpDisabled ? (
              <div
                className="rounded-md border border-destructive/50 bg-destructive/10 px-3 py-2 text-sm text-destructive"
                role="alert"
              >
                MCP access is disabled for this tenant by administrator policy. You cannot approve
                this request until the policy allows MCP access.
              </div>
            ) : null}

            <ClientInfoBlock info={info} />

            <div className="space-y-2">
              <Label className="text-xs text-muted-foreground">Access scope</Label>
              <div className="flex flex-col gap-2 sm:flex-row">
                <ScopeOption
                  label={SCOPE_LABEL.read_only}
                  description="Read organization data via MCP"
                  selected={selectedScope === 'read_only'}
                  disabled={mcpDisabled || !info.allowed_scopes.includes('read_only')}
                  onSelect={() => setSelectedScope('read_only')}
                />
                <ScopeOption
                  label={SCOPE_LABEL.read_write}
                  description="Read and modify via MCP"
                  selected={selectedScope === 'read_write'}
                  disabled={mcpDisabled || !readWriteAllowed}
                  onSelect={() => setSelectedScope('read_write')}
                />
              </div>
            </div>

            {actionError ? (
              <div
                className="rounded-md border border-destructive/50 bg-destructive/10 px-3 py-2 text-sm text-destructive"
                role="alert"
              >
                {actionError}
              </div>
            ) : null}
          </div>
        ) : null}

        {!approvedResult && !loadingInfo && !infoError && info ? (
          <DialogFooter className="gap-2 sm:gap-0">
            <Button
              type="button"
              variant="outline"
              disabled={submitting}
              onClick={() => void postConsent(false)}
            >
              Deny
            </Button>
            <Button
              type="button"
              disabled={submitting || mcpDisabled}
              onClick={() => void postConsent(true)}
            >
              Approve Access
            </Button>
          </DialogFooter>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}

function ClientInfoBlock({ info }: { info: AuthorizeInfo }) {
  return (
    <div className="rounded-lg border border-border bg-muted/40 p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-foreground">{info.client_name}</span>
        <Badge variant="outline" className="font-mono text-xs font-normal">
          {info.client_id}
        </Badge>
      </div>
      <Separator className="my-3" />
      <dl className="grid gap-1.5 text-xs">
        <div className="flex justify-between gap-2">
          <dt className="text-muted-foreground">Signed in as</dt>
          <dd className="font-mono text-foreground">{info.actor_id}</dd>
        </div>
        <div className="flex justify-between gap-2">
          <dt className="text-muted-foreground">Tenant</dt>
          <dd className="font-mono text-foreground">{info.tenant_slug}</dd>
        </div>
        <div className="flex items-center justify-between gap-2">
          <dt className="text-muted-foreground">Tenant MCP policy</dt>
          <dd>
            <Badge variant={mcpPolicyBadgeVariant(info.mcp_policy)} className="text-xs">
              {MCP_POLICY_LABEL[info.mcp_policy]}
            </Badge>
          </dd>
        </div>
      </dl>
    </div>
  )
}

function ScopeOption({
  label,
  description,
  selected,
  disabled,
  onSelect,
}: {
  label: string
  description: string
  selected: boolean
  disabled: boolean
  onSelect: () => void
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={onSelect}
      className={cn(
        'flex flex-1 flex-col rounded-lg border px-3 py-2 text-left text-sm transition-colors',
        selected
          ? 'border-primary bg-primary/10 text-foreground'
          : 'border-border bg-background text-muted-foreground hover:bg-accent hover:text-accent-foreground',
        disabled && 'cursor-not-allowed opacity-50',
      )}
    >
      <span className="font-medium text-foreground">{label}</span>
      <span className="text-xs text-muted-foreground">{description}</span>
    </button>
  )
}

export function OAuthConsentDialog() {
  const query = useMemo(() => parseOAuthQuery(), [])
  if (!query) return null
  return <OAuthConsentDialogBody query={query} />
}