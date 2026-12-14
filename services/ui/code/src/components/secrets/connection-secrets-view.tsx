import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { PlusIcon, RefreshCwIcon, Trash2Icon } from 'lucide-react'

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
import { ScrollArea } from '@/components/ui/scroll-area'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

const CONNECTOR_TYPES = [
  'salesforce',
  'gong',
  'zendesk',
  'analytics',
  'github',
  'cursor',
  'claude_code',
  'vercel',
  'aws',
] as const

export type ConnectorType = (typeof CONNECTOR_TYPES)[number]

type SecretUsedBy = {
  agent_id: string
  agent_slug?: string
  agent_name?: string
  slug?: string
  name?: string
}

export type SecretItem = {
  id: string
  name: string
  connector_type: ConnectorType | string
  masked_hint: string
  metadata: Record<string, unknown>
  used_by: SecretUsedBy[]
  created_at: string
  updated_at: string
}

const CONNECTOR_LABEL: Record<string, string> = {
  salesforce: 'Salesforce',
  gong: 'Gong',
  zendesk: 'Zendesk',
  analytics: 'Analytics',
  github: 'GitHub',
  cursor: 'Cursor',
  claude_code: 'Claude Code',
  vercel: 'Vercel',
  aws: 'AWS',
}

const selectClassName =
  'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50'

function connectorLabel(type: string): string {
  return CONNECTOR_LABEL[type] ?? type
}

function agentDisplayName(entry: SecretUsedBy): string {
  return entry.agent_name ?? entry.name ?? entry.agent_slug ?? entry.slug ?? entry.agent_id
}

function formatTimestamp(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function queryErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

async function parseApiError(res: Response): Promise<string> {
  const data = (await res.json()) as { detail?: string }
  return data.detail || `HTTP ${res.status}`
}

function parseMetadataInput(raw: string): Record<string, unknown> {
  const trimmed = raw.trim()
  if (!trimmed) return {}
  if (trimmed.startsWith('{')) {
    const parsed = JSON.parse(trimmed) as unknown
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      throw new Error('Metadata JSON must be an object.')
    }
    return parsed as Record<string, unknown>
  }
  return { note: trimmed }
}

async function fetchSecrets(connectorType?: string): Promise<SecretItem[]> {
  const params = connectorType ? `?connector_type=${encodeURIComponent(connectorType)}` : ''
  const res = await fetch(`${apiBase}/v1/secrets${params}`)
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { secrets: SecretItem[] }
  return data.secrets ?? []
}

export function ConnectionSecretsView() {
  const queryClient = useQueryClient()
  const [providerFilter, setProviderFilter] = useState<'all' | ConnectorType>('all')
  const [addOpen, setAddOpen] = useState(false)
  const [rotateTarget, setRotateTarget] = useState<SecretItem | null>(null)
  const [deleteErrors, setDeleteErrors] = useState<Record<string, string>>({})

  const filterParam = providerFilter === 'all' ? undefined : providerFilter
  const secretsQuery = useQuery({
    queryKey: ['secrets', filterParam ?? 'all'],
    queryFn: () => fetchSecrets(filterParam),
  })

  const secrets = useMemo(() => secretsQuery.data ?? [], [secretsQuery.data])

  const loadError = secretsQuery.error ? queryErrorMessage(secretsQuery.error) : null

  async function refreshSecrets() {
    await queryClient.invalidateQueries({ queryKey: ['secrets'] })
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ScrollArea className="h-full">
        <div className="space-y-6 p-6">
          <SecretsPageHeader
            providerFilter={providerFilter}
            onProviderFilterChange={setProviderFilter}
            onAdd={() => setAddOpen(true)}
          />

          {loadError ? <p className="text-sm text-destructive">{loadError}</p> : null}

          <Card>
            <CardHeader className="border-b">
              <CardTitle className="text-base">Vault entries</CardTitle>
              <CardDescription>
                {secretsQuery.isLoading
                  ? 'Loading…'
                  : `${secrets.length} secret${secrets.length === 1 ? '' : 's'}${
                      providerFilter !== 'all' ? ` · ${connectorLabel(providerFilter)}` : ''
                    }`}
              </CardDescription>
            </CardHeader>
            <CardContent className="p-0">
              {secretsQuery.isLoading ? (
                <p className="p-6 text-sm text-muted-foreground">Loading connection secrets…</p>
              ) : secrets.length === 0 ? (
                <p className="p-6 text-sm text-muted-foreground">
                  No secrets yet. Add a provider-scoped credential to bind from connector nodes.
                </p>
              ) : (
                <SecretsTable
                  secrets={secrets}
                  deleteErrors={deleteErrors}
                  onRotate={setRotateTarget}
                  onDelete={async (secret) => {
                    if (secret.used_by.length > 0) {
                      setDeleteErrors((prev) => ({
                        ...prev,
                        [secret.id]:
                          'This secret is bound to active connectors. Unbind them before deleting.',
                      }))
                      return
                    }
                    setDeleteErrors((prev) => {
                      const next = { ...prev }
                      delete next[secret.id]
                      return next
                    })
                    try {
                      const res = await fetch(`${apiBase}/v1/secrets/${secret.id}`, {
                        method: 'DELETE',
                      })
                      if (!res.ok) {
                        const msg = await parseApiError(res)
                        setDeleteErrors((prev) => ({ ...prev, [secret.id]: msg }))
                        return
                      }
                      await refreshSecrets()
                    } catch (err) {
                      setDeleteErrors((prev) => ({
                        ...prev,
                        [secret.id]: err instanceof Error ? err.message : String(err),
                      }))
                    }
                  }}
                />
              )}
            </CardContent>
          </Card>
        </div>
      </ScrollArea>

      <AddSecretDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        onCreated={async () => {
          await refreshSecrets()
        }}
      />

      <RotateSecretDialog
        key={rotateTarget?.id ?? 'rotate-closed'}
        secret={rotateTarget}
        onOpenChange={(open) => {
          if (!open) setRotateTarget(null)
        }}
        onRotated={async () => {
          setRotateTarget(null)
          await refreshSecrets()
        }}
      />
    </div>
  )
}

function SecretsPageHeader({
  providerFilter,
  onProviderFilterChange,
  onAdd,
}: {
  providerFilter: 'all' | ConnectorType
  onProviderFilterChange: (value: 'all' | ConnectorType) => void
  onAdd: () => void
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="space-y-1">
        <h1 className="text-lg font-semibold">Connection Secrets</h1>
        <p className="max-w-lg text-sm text-muted-foreground">
          Write-only, provider-scoped credentials stored in the tenant vault. Secret values are
          never shown after save — only a masked hint and binding metadata.
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="Filter by provider"
          value={providerFilter}
          onChange={(e) =>
            onProviderFilterChange(
              e.target.value === 'all' ? 'all' : (e.target.value as ConnectorType),
            )
          }
          className={cn(selectClassName, 'w-auto min-w-40')}
        >
          <option value="all">All providers</option>
          {CONNECTOR_TYPES.map((type) => (
            <option key={type} value={type}>
              {connectorLabel(type)}
            </option>
          ))}
        </select>
        <Button type="button" onClick={onAdd}>
          <PlusIcon className="size-4" />
          Add Secret
        </Button>
      </div>
    </div>
  )
}

function SecretsTable({
  secrets,
  deleteErrors,
  onRotate,
  onDelete,
}: {
  secrets: SecretItem[]
  deleteErrors: Record<string, string>
  onRotate: (secret: SecretItem) => void
  onDelete: (secret: SecretItem) => void
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-border bg-muted/40 text-left text-xs text-muted-foreground">
            <th className="px-4 py-3 font-medium">Name</th>
            <th className="px-4 py-3 font-medium">Provider</th>
            <th className="px-4 py-3 font-medium">Masked hint</th>
            <th className="px-4 py-3 font-medium">Bound connectors</th>
            <th className="px-4 py-3 font-medium">Updated</th>
            <th className="px-4 py-3 font-medium text-right">Actions</th>
          </tr>
        </thead>
        <tbody>
          {secrets.map((secret) => {
            const inUse = secret.used_by.length > 0
            const deleteError = deleteErrors[secret.id]
            return (
              <tr key={secret.id} className="border-b border-border align-top">
                <td className="px-4 py-3">
                  <div className="font-medium">{secret.name}</div>
                  {deleteError ? (
                    <p className="mt-1 text-xs text-destructive">{deleteError}</p>
                  ) : inUse ? (
                    <p className="mt-1 text-xs text-muted-foreground">
                      Delete blocked while bound to {secret.used_by.length} connector
                      {secret.used_by.length === 1 ? '' : 's'}.
                    </p>
                  ) : null}
                </td>
                <td className="px-4 py-3">
                  <Badge variant="outline">{connectorLabel(secret.connector_type)}</Badge>
                </td>
                <td className="px-4 py-3 font-mono text-xs text-muted-foreground">
                  {secret.masked_hint || '—'}
                </td>
                <td className="px-4 py-3">
                  {secret.used_by.length === 0 ? (
                    <span className="text-muted-foreground">Unused</span>
                  ) : (
                    <div className="flex flex-wrap gap-1">
                      {secret.used_by.map((entry) => (
                        <Badge key={entry.agent_id} variant="secondary">
                          {agentDisplayName(entry)}
                        </Badge>
                      ))}
                    </div>
                  )}
                </td>
                <td className="px-4 py-3 text-muted-foreground">
                  {formatTimestamp(secret.updated_at)}
                </td>
                <td className="px-4 py-3">
                  <div className="flex justify-end gap-2">
                    <Button type="button" size="sm" variant="outline" onClick={() => onRotate(secret)}>
                      <RefreshCwIcon className="size-4" />
                      Rotate
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={inUse}
                      onClick={() => onDelete(secret)}
                    >
                      <Trash2Icon className="size-4" />
                      Delete
                    </Button>
                  </div>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function AddSecretDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCreated: () => Promise<void>
}) {
  const [name, setName] = useState('')
  const [connectorType, setConnectorType] = useState<ConnectorType>('salesforce')
  const [secretValue, setSecretValue] = useState('')
  const [metadataRaw, setMetadataRaw] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function reset() {
    setName('')
    setConnectorType('salesforce')
    setSecretValue('')
    setMetadataRaw('')
    setError(null)
  }

  async function submit() {
    if (!name.trim()) {
      setError('Name is required.')
      return
    }
    if (!secretValue.trim()) {
      setError('Secret value is required.')
      return
    }
    let metadata: Record<string, unknown> = {}
    try {
      metadata = parseMetadataInput(metadataRaw)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      return
    }

    setSubmitting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/secrets`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: name.trim(),
          connector_type: connectorType,
          secret_value: secretValue,
          metadata,
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      onOpenChange(false)
      reset()
      await onCreated()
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
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add secret</DialogTitle>
          <DialogDescription>
            Store a write-only credential scoped to a single provider. The raw value cannot be read
            back after submission.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <div className="space-y-2">
            <Label htmlFor="secret-name">Name</Label>
            <Input
              id="secret-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Production Salesforce"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="secret-provider">Provider</Label>
            <select
              id="secret-provider"
              value={connectorType}
              onChange={(e) => setConnectorType(e.target.value as ConnectorType)}
              className={selectClassName}
            >
              {CONNECTOR_TYPES.map((type) => (
                <option key={type} value={type}>
                  {connectorLabel(type)}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="secret-value">Secret value</Label>
            <Input
              id="secret-value"
              type="password"
              autoComplete="new-password"
              value={secretValue}
              onChange={(e) => setSecretValue(e.target.value)}
              placeholder="Write-only — not shown after save"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="secret-metadata">Metadata (optional)</Label>
            <Textarea
              id="secret-metadata"
              value={metadataRaw}
              onChange={(e) => setMetadataRaw(e.target.value)}
              placeholder='{"env":"prod"} or a short note'
              rows={3}
            />
          </div>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="button" onClick={submit} disabled={submitting}>
            {submitting ? 'Saving…' : 'Add secret'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function RotateSecretDialog({
  secret,
  onOpenChange,
  onRotated,
}: {
  secret: SecretItem | null
  onOpenChange: (open: boolean) => void
  onRotated: () => Promise<void>
}) {
  const [name, setName] = useState(() => secret?.name ?? '')
  const [secretValue, setSecretValue] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const open = secret !== null

  async function submit() {
    if (!secret) return
    if (!secretValue.trim() && name.trim() === secret.name) {
      setError('Enter a new secret value or update the name.')
      return
    }
    const body: { name?: string; secret_value?: string } = {}
    if (secretValue.trim()) body.secret_value = secretValue
    if (name.trim() && name.trim() !== secret.name) body.name = name.trim()
    if (Object.keys(body).length === 0) {
      setError('No changes to save.')
      return
    }

    setSubmitting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/secrets/${secret.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await onRotated()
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
        if (!next) {
          setName('')
          setSecretValue('')
          setError(null)
        }
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Rotate secret</DialogTitle>
          <DialogDescription>
            Update the credential in place for {secret?.name ?? 'this entry'}. The secret id stays
            the same so bound connectors keep working.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <div className="space-y-2">
            <Label htmlFor="rotate-name">Name</Label>
            <Input
              id="rotate-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={secret?.name}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="rotate-value">New secret value</Label>
            <Input
              id="rotate-value"
              type="password"
              autoComplete="new-password"
              value={secretValue}
              onChange={(e) => setSecretValue(e.target.value)}
              placeholder="Write-only — replaces vault value"
            />
          </div>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="button" onClick={submit} disabled={submitting}>
            {submitting ? 'Saving…' : 'Rotate secret'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}