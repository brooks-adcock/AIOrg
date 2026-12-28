import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { PlusIcon } from 'lucide-react'

import {
  CopyTextButton,
  fetchSsoConnections,
  queryErrorMessage,
  SSO_STRATEGY_LABEL,
  type SsoConnection,
  type SsoStrategy,
} from '@/components/access/access-shared'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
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
import { apiBase, parseApiError, selectClassName, slugify } from '@/lib/api'

function SsoStatusBadge({ status, connectionId }: { status: string; connectionId: string }) {
  const variant = status === 'active' ? 'secondary' : 'outline'
  return (
    <Badge variant={variant} data-testid={`sso-status-${connectionId}`}>
      {status}
    </Badge>
  )
}

export function EnterpriseSsoCard() {
  const queryClient = useQueryClient()
  const [addOpen, setAddOpen] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [toggleBusy, setToggleBusy] = useState<string | null>(null)
  const [deleteBusy, setDeleteBusy] = useState<string | null>(null)

  const connectionsQuery = useQuery({
    queryKey: ['rbac', 'sso-connections'],
    queryFn: fetchSsoConnections,
  })

  const connections = connectionsQuery.data ?? []

  async function toggleConnection(conn: SsoConnection) {
    setToggleBusy(conn.id)
    setActionError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/sso-connections/${conn.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          status: conn.status === 'active' ? 'disabled' : 'active',
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['rbac', 'sso-connections'] })
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setToggleBusy(null)
    }
  }

  async function deleteConnection(connectionId: string) {
    setDeleteBusy(connectionId)
    setActionError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/sso-connections/${connectionId}`, {
        method: 'DELETE',
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['rbac', 'sso-connections'] })
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setDeleteBusy(null)
    }
  }

  return (
    <>
      <Card data-testid="enterprise-sso-card">
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="text-base">Enterprise SSO connections</CardTitle>
              <CardDescription>
                Configure Auth0 Enterprise connections and self-service setup links for your IdP.
              </CardDescription>
            </div>
            <Button
              type="button"
              size="sm"
              data-testid="add-sso-connection-button"
              onClick={() => setAddOpen(true)}
            >
              <PlusIcon className="size-4" />
              Add SSO Connection
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4 p-6">
          {connectionsQuery.error ? (
            <p className="text-sm text-destructive">{queryErrorMessage(connectionsQuery.error)}</p>
          ) : null}
          {actionError ? <p className="text-sm text-destructive">{actionError}</p> : null}
          {connectionsQuery.isLoading ? (
            <p className="text-sm text-muted-foreground">Loading connections…</p>
          ) : connections.length === 0 ? (
            <p className="text-sm text-muted-foreground">No SSO connections yet.</p>
          ) : (
            <div className="space-y-3">
              {connections.map((conn) => {
                const strategyLabel =
                  SSO_STRATEGY_LABEL[conn.strategy as SsoStrategy] ?? conn.strategy
                const isActive = conn.status === 'active'
                return (
                  <div key={conn.id} className="space-y-3 rounded-lg border border-border p-4">
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-medium">{conn.display_name}</span>
                          <Badge variant="outline">{strategyLabel}</Badge>
                          <SsoStatusBadge status={conn.status} connectionId={conn.id} />
                        </div>
                        <div className="flex flex-wrap gap-1">
                          {conn.domains.map((domain) => (
                            <Badge key={domain} variant="secondary">
                              {domain}
                            </Badge>
                          ))}
                        </div>
                        {conn.ticket_url ? (
                          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                            <span
                              className="break-all font-mono text-xs text-muted-foreground"
                              data-testid={`sso-ticket-url-${conn.id}`}
                            >
                              {conn.ticket_url}
                            </span>
                            <CopyTextButton text={conn.ticket_url} label="Copy Setup Link" />
                          </div>
                        ) : null}
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          data-testid={`toggle-sso-${conn.id}`}
                          disabled={toggleBusy === conn.id}
                          onClick={() => toggleConnection(conn)}
                        >
                          {toggleBusy === conn.id
                            ? 'Updating…'
                            : isActive
                              ? 'Disable'
                              : 'Enable'}
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={deleteBusy === conn.id}
                          data-testid={`delete-sso-${conn.id}`}
                          onClick={() => deleteConnection(conn.id)}
                        >
                          {deleteBusy === conn.id ? 'Deleting…' : 'Delete'}
                        </Button>
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </CardContent>
      </Card>

      <AddSsoConnectionDialog open={addOpen} onOpenChange={setAddOpen} />
    </>
  )
}

function AddSsoConnectionDialog({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const queryClient = useQueryClient()
  const [displayName, setDisplayName] = useState('')
  const [name, setName] = useState('')
  const [nameTouched, setNameTouched] = useState(false)
  const [strategy, setStrategy] = useState<SsoStrategy>('samlp')
  const [domains, setDomains] = useState('')
  const [showAsButton, setShowAsButton] = useState(true)
  const [assignMembershipOnLogin, setAssignMembershipOnLogin] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function reset() {
    setDisplayName('')
    setName('')
    setNameTouched(false)
    setStrategy('samlp')
    setDomains('')
    setShowAsButton(true)
    setAssignMembershipOnLogin(true)
    setError(null)
  }

  function onDisplayNameChange(value: string) {
    setDisplayName(value)
    if (!nameTouched) setName(slugify(value))
  }

  async function submit() {
    if (!displayName.trim()) {
      setError('Display name is required.')
      return
    }
    const finalName = (nameTouched ? name : slugify(displayName)).trim()
    if (!finalName) {
      setError('Connection name is required.')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/sso-connections`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          display_name: displayName.trim(),
          name: finalName,
          strategy,
          domains: domains
            .split(',')
            .map((d) => d.trim())
            .filter(Boolean),
          show_as_button: showAsButton,
          assign_membership_on_login: assignMembershipOnLogin,
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['rbac', 'sso-connections'] })
      onOpenChange(false)
      reset()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next)
        if (!next) reset()
      }}
    >
      <DialogContent className="max-h-screen overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Add SSO connection</DialogTitle>
          <DialogDescription>
            Create an Auth0 Enterprise connection with a self-service setup ticket for your IdP
            administrator.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <div className="space-y-2">
            <Label htmlFor="sso-display-name">Display name</Label>
            <Input
              id="sso-display-name"
              data-testid="sso-display-name-input"
              value={displayName}
              onChange={(e) => onDisplayNameChange(e.target.value)}
              placeholder="Acme Okta SAML"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="sso-name">Connection name</Label>
            <Input
              id="sso-name"
              data-testid="sso-name-input"
              value={name}
              onChange={(e) => {
                setNameTouched(true)
                setName(e.target.value)
              }}
              className="font-mono text-xs"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="sso-strategy">Strategy</Label>
            <select
              id="sso-strategy"
              data-testid="sso-strategy-select"
              className={selectClassName}
              value={strategy}
              onChange={(e) => setStrategy(e.target.value as SsoStrategy)}
            >
              <option value="samlp">SAML</option>
              <option value="oidc">OIDC</option>
              <option value="okta">Okta</option>
              <option value="waad">Microsoft Entra ID</option>
              <option value="google-apps">Google Workspace</option>
            </select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="sso-domains">Email domains</Label>
            <Input
              id="sso-domains"
              data-testid="sso-domains-input"
              value={domains}
              onChange={(e) => setDomains(e.target.value)}
              placeholder="acme.example, acme.io"
            />
          </div>
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="size-4 rounded border border-input"
              checked={showAsButton}
              onChange={(e) => setShowAsButton(e.target.checked)}
            />
            Show as login button on sign-in
          </label>
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="size-4 rounded border border-input"
              checked={assignMembershipOnLogin}
              onChange={(e) => setAssignMembershipOnLogin(e.target.checked)}
            />
            Assign organization membership on login
          </label>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            data-testid="submit-sso-connection-button"
            disabled={submitting || !displayName.trim()}
            onClick={submit}
          >
            {submitting ? 'Creating…' : 'Add connection'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
