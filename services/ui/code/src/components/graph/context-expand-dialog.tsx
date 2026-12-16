import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  CompassIcon,
  FileTextIcon,
  LayersIcon,
  PencilIcon,
  PlusIcon,
  SearchIcon,
  XIcon,
  type LucideIcon,
} from 'lucide-react'
import { toast } from 'sonner'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import {
  NODE_KIND_CLASS,
  NODE_KIND_LABEL,
  departmentLabel,
  type CollectionMode,
} from '@/lib/graph-types'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

export type ContextExpandDialogProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  contextId: string | null
  onSaved?: () => void
}

type EffectivePermission = 'minimum' | 'view' | 'edit' | 'admin'

type ContextVersionSummary = {
  id: string
  version_num: number
  actor_type: string
  actor_id: string
  change_summary?: string | null
  reviewed_at?: string | null
  created_at?: string | null
}

type CollectionChildSummary = {
  id: string
  path: string
  title: string
  description?: string
  properties?: Record<string, unknown>
  updated_at?: string | null
}

type ContextConfigure = {
  properties: Record<string, unknown>
  markdown: string
  current_version_id: string | null
  version_num: number | null
  versions: ContextVersionSummary[]
  children: CollectionChildSummary[]
}

type ContextDetail = {
  id: string
  parent_context_id: string | null
  node_kind: 'document' | 'guidance' | 'collection'
  collection_mode: CollectionMode | null
  path: string
  title: string
  description?: string
  department?: string
  is_enabled?: boolean
  effective_permission: EffectivePermission
  configure: ContextConfigure
  status?: { child_count?: number }
}

const COLLECTION_MODE_LABEL: Record<CollectionMode, string> = {
  append_only: 'Append-only',
  keyed: 'Keyed',
}

type VersionSnapshot = {
  id: string
  context_id: string
  version_num: number
  is_current: boolean
  actor_type: string
  actor_id: string
  change_summary?: string | null
  created_at?: string | null
  properties: Record<string, unknown>
  markdown: string
  sources: {
    source_version_id: string
    context_id: string
    path: string
    title: string
    version_num: number
  }[]
}

type WorkspaceMode = 'document' | 'history'

type PropertiesEditorMode = 'fields' | 'json'

async function loadContext(id: string): Promise<ContextDetail> {
  const res = await fetch(`${apiBase}/v1/contexts/${id}`)
  const data = (await res.json()) as ContextDetail & { detail?: string; error?: string }
  if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`)
  return data
}

async function loadVersion(contextId: string, versionId: string): Promise<VersionSnapshot> {
  const res = await fetch(`${apiBase}/v1/contexts/${contextId}/versions/${versionId}`)
  const data = (await res.json()) as VersionSnapshot & { detail?: string; error?: string }
  if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`)
  return data
}

type ContextKind = 'document' | 'guidance' | 'collection'

const CONTEXT_KIND_ICON: Record<ContextKind, LucideIcon> = {
  document: FileTextIcon,
  guidance: CompassIcon,
  collection: LayersIcon,
}

function ContextTypeIdentity({ kind }: { kind: ContextKind }) {
  const kindClass = NODE_KIND_CLASS[kind]
  const Icon = CONTEXT_KIND_ICON[kind]
  return (
    <div className="flex min-w-0 items-center gap-2" data-testid="context-expand-type-header">
      <span className={cn('grid size-6 shrink-0 place-items-center rounded-md bg-muted', kindClass.text)}>
        <Icon className="size-3.5" />
      </span>
      <span className={cn('truncate text-xs font-semibold uppercase tracking-wide', kindClass.text)}>
        {NODE_KIND_LABEL[kind]}
      </span>
    </div>
  )
}

function canEditPermission(permission: EffectivePermission): boolean {
  return permission === 'edit' || permission === 'admin'
}

function canAdminPermission(permission: EffectivePermission): boolean {
  return permission === 'admin'
}

function formatPropertyValue(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function PropertyBadges({ properties }: { properties: Record<string, unknown> }) {
  const entries = Object.entries(properties).filter(
    ([, value]) => value !== undefined && value !== '',
  )
  if (!entries.length) {
    return <p className="text-xs text-muted-foreground">No structured properties.</p>
  }
  return (
    <div className="flex flex-wrap gap-2">
      {entries.map(([key, value]) => (
        <Badge key={key} variant="secondary" className="text-xs font-normal">
          <span className="text-muted-foreground">{key}:</span>{' '}
          <span className="font-medium">{formatPropertyValue(value)}</span>
        </Badge>
      ))}
    </div>
  )
}

function PropertiesFieldsEditor({
  properties,
  onChange,
}: {
  properties: Record<string, unknown>
  onChange: (next: Record<string, unknown>) => void
}) {
  const entries = Object.entries(properties)
  if (!entries.length) {
    return (
      <p className="text-xs text-muted-foreground">
        No properties yet. Add keys in JSON mode or commit with an empty object.
      </p>
    )
  }
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {entries.map(([key, value]) => (
        <div key={key} className="grid gap-1">
          <Label className="text-xs capitalize">{key}</Label>
          <Input
            value={formatPropertyValue(value)}
            onChange={(e) => onChange({ ...properties, [key]: e.target.value })}
          />
        </div>
      ))}
    </div>
  )
}

export function ContextExpandDialog({
  open,
  onOpenChange,
  contextId,
  onSaved,
}: ContextExpandDialogProps) {
  const [rootLoading, setRootLoading] = useState(false)
  const [docLoading, setDocLoading] = useState(false)
  const [rootError, setRootError] = useState<string | null>(null)
  const [root, setRoot] = useState<ContextDetail | null>(null)
  const [activeDoc, setActiveDoc] = useState<ContextDetail | null>(null)
  const [selectedChildId, setSelectedChildId] = useState<string | null>(null)
  const [creatingChild, setCreatingChild] = useState(false)
  const [childSearch, setChildSearch] = useState('')
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>('document')
  const [editingProperties, setEditingProperties] = useState(false)
  const [propertiesMode, setPropertiesMode] = useState<PropertiesEditorMode>('fields')
  const [headerTitle, setHeaderTitle] = useState('')
  const [headerDescription, setHeaderDescription] = useState('')
  const [savingHeader, setSavingHeader] = useState(false)
  const [togglingEnabled, setTogglingEnabled] = useState(false)
  const [draftProperties, setDraftProperties] = useState<Record<string, unknown>>({})
  const [propertiesJson, setPropertiesJson] = useState('{}')
  const [draftMarkdown, setDraftMarkdown] = useState('')
  const [changeSummary, setChangeSummary] = useState('')
  const [newItemKey, setNewItemKey] = useState('')
  const [newItemTitle, setNewItemTitle] = useState('')
  const [newItemSummary, setNewItemSummary] = useState('Initial version')
  const [saving, setSaving] = useState(false)
  const [versionLoading, setVersionLoading] = useState(false)
  const [selectedVersionId, setSelectedVersionId] = useState<string | null>(null)
  const [versionSnapshot, setVersionSnapshot] = useState<VersionSnapshot | null>(null)

  const isCollection = root?.node_kind === 'collection'
  const collectionMode = root?.collection_mode ?? null
  const activeDocId = activeDoc?.id ?? null
  const headerTarget = creatingChild ? null : (activeDoc ?? root)

  const versionsWithCurrent = useMemo(() => {
    if (!activeDoc) return []
    const currentId = activeDoc.configure.current_version_id
    return (activeDoc.configure.versions ?? []).map((v) => ({
      ...v,
      is_current: v.id === currentId,
    }))
  }, [activeDoc])

  const appendOnlyChildFrozen = Boolean(
    activeDoc?.parent_context_id &&
      collectionMode === 'append_only' &&
      (activeDoc.configure.version_num ?? 0) >= 1 &&
      !creatingChild,
  )

  const editable =
    canEditPermission(activeDoc?.effective_permission ?? root?.effective_permission ?? 'view') &&
    !appendOnlyChildFrozen

  const canEditHeader = Boolean(headerTarget) && canEditPermission(headerTarget!.effective_permission)
  const canAdminHeader = Boolean(headerTarget) && canAdminPermission(headerTarget!.effective_permission)

  const savedHeaderTitle = headerTarget?.title ?? ''
  const savedHeaderDescription = headerTarget?.description ?? ''
  const isHeaderDirty =
    Boolean(headerTarget) &&
    !creatingChild &&
    (headerTitle.trim() !== savedHeaderTitle.trim() || headerDescription !== savedHeaderDescription)

  const savedMarkdown = activeDoc?.configure.markdown ?? ''
  const savedPropertiesJson = useMemo(
    () => JSON.stringify(activeDoc?.configure.properties ?? {}, null, 2),
    [activeDoc],
  )
  const isMarkdownDirty = Boolean(activeDoc) && !creatingChild && draftMarkdown !== savedMarkdown
  const isPropertiesDirty = useMemo(() => {
    if (!activeDoc || creatingChild) return false
    if (propertiesMode === 'json') {
      return propertiesJson !== savedPropertiesJson
    }
    return JSON.stringify(draftProperties, null, 2) !== savedPropertiesJson
  }, [activeDoc, creatingChild, draftProperties, propertiesJson, propertiesMode, savedPropertiesJson])
  const isDocumentDirty = isMarkdownDirty || isPropertiesDirty

  const syncHeaderFields = useCallback((target: ContextDetail | null) => {
    setHeaderTitle(target?.title ?? '')
    setHeaderDescription(target?.description ?? '')
  }, [])

  const refreshRoot = useCallback(async () => {
    if (!contextId) return null
    const data = await loadContext(contextId)
    setRoot(data)
    return data
  }, [contextId])

  const refreshActiveDoc = useCallback(
    async (docId: string) => {
      setDocLoading(true)
      try {
        const data = await loadContext(docId)
        setActiveDoc(data)
        syncHeaderFields(data)
        return data
      } finally {
        setDocLoading(false)
      }
    },
    [syncHeaderFields],
  )

  useEffect(() => {
    if (!open || !contextId) return
    let cancelled = false
    ;(async () => {
      setRootLoading(true)
      setRootError(null)
      setRoot(null)
      setActiveDoc(null)
      setSelectedChildId(null)
      setCreatingChild(false)
      setEditingProperties(false)
      setPropertiesMode('fields')
      setWorkspaceMode('document')
      setSelectedVersionId(null)
      setVersionSnapshot(null)
      syncHeaderFields(null)
      try {
        const data = await loadContext(contextId)
        if (cancelled) return
        setRoot(data)
        syncHeaderFields(data)
        if (data.node_kind !== 'collection') {
          setActiveDoc(data)
        }
      } catch (err) {
        if (!cancelled) {
          setRootError(err instanceof Error ? err.message : String(err))
        }
      } finally {
        if (!cancelled) setRootLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [open, contextId, syncHeaderFields])

  useEffect(() => {
    if (!open) {
      setChildSearch('')
      setChangeSummary('')
      setEditingProperties(false)
    }
  }, [open])

  useEffect(() => {
    if (creatingChild) {
      setDraftProperties({})
      setPropertiesJson('{}')
      setDraftMarkdown(newItemTitle ? `# ${newItemTitle}\n` : '# New item\n')
      return
    }
    if (!activeDoc) return
    const props = activeDoc.configure.properties ?? {}
    setDraftProperties(props)
    setPropertiesJson(JSON.stringify(props, null, 2))
    setDraftMarkdown(activeDoc.configure.markdown ?? '')
  }, [activeDoc, creatingChild, newItemTitle])

  useEffect(() => {
    if (workspaceMode !== 'history' || !selectedVersionId || !activeDocId) return
    let cancelled = false
    ;(async () => {
      setVersionLoading(true)
      try {
        const snap = await loadVersion(activeDocId, selectedVersionId)
        if (!cancelled) setVersionSnapshot(snap)
      } catch (err) {
        if (!cancelled) {
          toast.error(err instanceof Error ? err.message : 'Could not load version')
        }
      } finally {
        if (!cancelled) setVersionLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [workspaceMode, selectedVersionId, activeDocId])

  const filteredChildren = useMemo(() => {
    const children = root?.configure.children ?? []
    const q = childSearch.trim().toLowerCase()
    if (!q) return children
    return children.filter((child) => {
      const hay = `${child.title} ${child.path} ${JSON.stringify(child.properties ?? {})}`.toLowerCase()
      return hay.includes(q)
    })
  }, [root?.configure.children, childSearch])

  function resolvedProperties(): Record<string, unknown> {
    if (propertiesMode === 'json') {
      const parsed = JSON.parse(propertiesJson) as unknown
      if (parsed === null || Array.isArray(parsed) || typeof parsed !== 'object') {
        throw new Error('Properties JSON must be an object')
      }
      return parsed as Record<string, unknown>
    }
    return draftProperties
  }

  function resetHeaderDetails() {
    setHeaderTitle(savedHeaderTitle)
    setHeaderDescription(savedHeaderDescription)
  }

  function resetDocumentDraft() {
    if (!activeDoc) return
    const props = activeDoc.configure.properties ?? {}
    setDraftProperties(props)
    setPropertiesJson(JSON.stringify(props, null, 2))
    setDraftMarkdown(activeDoc.configure.markdown ?? '')
    setChangeSummary('')
    setEditingProperties(false)
    setPropertiesMode('fields')
  }

  async function saveHeaderDetails() {
    if (!headerTarget || !canEditHeader || !headerTitle.trim()) return
    setSavingHeader(true)
    try {
      const res = await fetch(`${apiBase}/v1/contexts/${headerTarget.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: headerTitle.trim(),
          description: headerDescription,
        }),
      })
      const data = (await res.json()) as { detail?: string }
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      toast.success('Saved')
      const refreshedRoot = await refreshRoot()
      if (activeDocId) {
        await refreshActiveDoc(activeDocId)
      } else if (refreshedRoot) {
        syncHeaderFields(refreshedRoot)
      }
      onSaved?.()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not save details')
    } finally {
      setSavingHeader(false)
    }
  }

  async function handleTurnOn() {
    if (!headerTarget || !canAdminHeader) return
    setTogglingEnabled(true)
    try {
      const res = await fetch(`${apiBase}/v1/contexts/${headerTarget.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ is_enabled: true }),
      })
      const data = (await res.json()) as { detail?: string }
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      toast.success('Turned on')
      const refreshedRoot = await refreshRoot()
      if (activeDocId) {
        await refreshActiveDoc(activeDocId)
      } else if (refreshedRoot) {
        syncHeaderFields(refreshedRoot)
      }
      onSaved?.()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not turn on node')
    } finally {
      setTogglingEnabled(false)
    }
  }

  async function handleSelectChild(childId: string) {
    setCreatingChild(false)
    setSelectedChildId(childId)
    setWorkspaceMode('document')
    setEditingProperties(false)
    setPropertiesMode('fields')
    setChangeSummary('')
    setSelectedVersionId(null)
    setVersionSnapshot(null)
    try {
      await refreshActiveDoc(childId)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not load item')
    }
  }

  function startNewItem() {
    setCreatingChild(true)
    setSelectedChildId(null)
    setActiveDoc(null)
    setWorkspaceMode('document')
    setEditingProperties(false)
    setPropertiesMode('fields')
    setSelectedVersionId(null)
    setVersionSnapshot(null)
    setNewItemKey('')
    setNewItemTitle('')
    setNewItemSummary('Initial version')
  }

  async function handleCreateChild() {
    if (!contextId || !root) return
    setSaving(true)
    try {
      const properties = resolvedProperties()
      const title = newItemTitle.trim() || 'Untitled'
      const body: Record<string, unknown> = {
        title,
        properties,
        markdown: draftMarkdown,
        change_summary: newItemSummary.trim() || 'Initial version',
      }
      const key = newItemKey.trim()
      if (key) body.key = key
      const res = await fetch(`${apiBase}/v1/contexts/${contextId}/children`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const data = (await res.json()) as ContextDetail & { detail?: string }
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      toast.success('Item created')
      setCreatingChild(false)
      setEditingProperties(false)
      setPropertiesMode('fields')
      const refreshed = await refreshRoot()
      if (refreshed) setRoot(refreshed)
      setActiveDoc(data)
      syncHeaderFields(data)
      setSelectedChildId(data.id)
      onSaved?.()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not create item')
    } finally {
      setSaving(false)
    }
  }

  async function handleCommitVersion() {
    if (!activeDocId) return
    setSaving(true)
    try {
      const properties = resolvedProperties()
      const res = await fetch(`${apiBase}/v1/contexts/${activeDocId}/versions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          properties,
          markdown: draftMarkdown,
          change_summary: changeSummary.trim() || 'Updated document',
        }),
      })
      const data = (await res.json()) as { detail?: string }
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      toast.success('New version committed')
      setChangeSummary('')
      setEditingProperties(false)
      setPropertiesMode('fields')
      if (contextId) await refreshRoot()
      await refreshActiveDoc(activeDocId)
      onSaved?.()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not commit version')
    } finally {
      setSaving(false)
    }
  }

  async function handleRevert(versionId: string, versionNum: number) {
    if (!activeDocId) return
    setSaving(true)
    try {
      const res = await fetch(
        `${apiBase}/v1/contexts/${activeDocId}/versions/${versionId}/revert`,
        { method: 'POST' },
      )
      const data = (await res.json()) as { detail?: string }
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      toast.success(`Reverted to v${versionNum}`)
      if (contextId) await refreshRoot()
      await refreshActiveDoc(activeDocId)
      setWorkspaceMode('document')
      setEditingProperties(false)
      setPropertiesMode('fields')
      setSelectedVersionId(null)
      setVersionSnapshot(null)
      onSaved?.()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not revert')
    } finally {
      setSaving(false)
    }
  }

  function renderCloseButton() {
    return (
      <DialogClose asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          data-testid="context-expand-close-btn"
          className="size-7 shrink-0 text-muted-foreground hover:text-foreground"
        >
          <XIcon className="size-4" />
          <span className="sr-only">Close</span>
        </Button>
      </DialogClose>
    )
  }

  function collapsePropertiesEditor() {
    if (propertiesMode === 'json') {
      try {
        const parsed = JSON.parse(propertiesJson) as unknown
        if (parsed === null || Array.isArray(parsed) || typeof parsed !== 'object') {
          toast.error('Properties JSON must be an object')
          return
        }
        setDraftProperties(parsed as Record<string, unknown>)
      } catch {
        toast.error('Fix JSON before closing properties editor')
        return
      }
    }
    setEditingProperties(false)
  }

  function renderWorkspaceHeader() {
    const doc = creatingChild ? null : activeDoc
    const title = creatingChild ? 'New collection item' : (headerTarget?.title ?? 'Context')
    const path = doc?.path ?? root?.path
    const kind = doc?.node_kind ?? (creatingChild ? 'document' : root?.node_kind)
    const versionNum = doc?.configure.version_num
    const isOff = Boolean(!creatingChild && headerTarget && headerTarget.is_enabled === false)
    const headerBusy = saving || savingHeader || togglingEnabled

    return (
      <div className="flex shrink-0 flex-col gap-3 border-b border-border bg-card px-4 py-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            {kind ? <ContextTypeIdentity kind={kind} /> : null}
            {!creatingChild && headerTarget?.department ? (
              <Badge
                variant="outline"
                data-testid="context-expand-department"
                className="text-xs font-normal text-muted-foreground"
              >
                {departmentLabel(headerTarget.department)}
              </Badge>
            ) : null}
            {!creatingChild && !activeDoc && collectionMode ? (
              <Badge variant="secondary" className="text-xs font-normal">
                {COLLECTION_MODE_LABEL[collectionMode]}
              </Badge>
            ) : null}
            {versionNum != null ? (
              <Badge variant="secondary" className="text-xs font-normal">
                v{versionNum}
              </Badge>
            ) : null}
          </div>
          {renderCloseButton()}
        </div>

        {isOff ? (
          <div
            data-testid="context-expand-off-banner"
            className="flex items-center justify-between gap-3 rounded-lg border border-status-off/60 bg-muted/70 px-3 py-2"
          >
            <div className="flex min-w-0 items-center gap-2.5">
              <span className="inline-block size-2.5 shrink-0 rounded-full bg-status-off" />
              <div className="min-w-0">
                <p className="text-xs font-semibold uppercase tracking-wide text-foreground">
                  Node is turned off
                </p>
                <p className="text-xs text-muted-foreground">
                  Execution and downstream triggers are paused while this node is off.
                </p>
              </div>
            </div>
            {canAdminHeader ? (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                className="shrink-0"
                disabled={headerBusy}
                onClick={() => void handleTurnOn()}
              >
                Turn on
              </Button>
            ) : null}
          </div>
        ) : null}

        {creatingChild ? (
          <div className="min-w-0 space-y-0.5">
            <DialogTitle className="text-left text-base sm:text-lg">{title}</DialogTitle>
            {path ? (
              <p className="truncate font-mono text-xs text-muted-foreground">{path}</p>
            ) : null}
          </div>
        ) : (
          <div className="min-w-0 space-y-1">
            <DialogTitle className="sr-only">{title}</DialogTitle>
            {canEditHeader ? (
              <>
                <Label htmlFor="context-expand-title-input" className="sr-only">
                  Title
                </Label>
                <input
                  id="context-expand-title-input"
                  type="text"
                  aria-label="Title"
                  value={headerTitle}
                  disabled={headerBusy}
                  placeholder="Add title…"
                  onChange={(e) => setHeaderTitle(e.target.value)}
                  className="-mx-2 w-full rounded-md border border-transparent bg-transparent px-2 py-1 text-lg font-semibold leading-snug text-foreground transition-colors hover:border-border/60 hover:bg-muted/40 focus-visible:border-input focus-visible:bg-background focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50"
                />
                <Label htmlFor="context-expand-description-input" className="sr-only">
                  Description
                </Label>
                <textarea
                  id="context-expand-description-input"
                  aria-label="Description"
                  rows={1}
                  value={headerDescription}
                  disabled={headerBusy}
                  placeholder="Add a description…"
                  onChange={(e) => setHeaderDescription(e.target.value)}
                  className="-mx-2 w-full resize-none rounded-md border border-transparent bg-transparent px-2 py-1 text-sm leading-snug text-muted-foreground transition-colors hover:border-border/60 hover:bg-muted/40 focus-visible:border-input focus-visible:bg-background focus-visible:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50"
                />
              </>
            ) : (
              <>
                <h2 className="text-lg font-semibold leading-snug text-foreground">{title}</h2>
                {savedHeaderDescription ? (
                  <p className="text-sm leading-snug text-muted-foreground">
                    {savedHeaderDescription}
                  </p>
                ) : null}
              </>
            )}
            {path ? (
              <p className="truncate font-mono text-xs text-muted-foreground">{path}</p>
            ) : null}
            {canEditHeader && isHeaderDirty ? (
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <Button
                  type="button"
                  size="sm"
                  disabled={headerBusy || !headerTitle.trim()}
                  onClick={() => void saveHeaderDetails()}
                >
                  {savingHeader ? 'Saving…' : 'Save details'}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={headerBusy}
                  onClick={resetHeaderDetails}
                >
                  Cancel
                </Button>
              </div>
            ) : null}
          </div>
        )}

        {!creatingChild && activeDoc ? (
          <Tabs
            value={workspaceMode}
            onValueChange={(next) => {
              if (next === 'document') {
                setWorkspaceMode('document')
                setSelectedVersionId(null)
                setVersionSnapshot(null)
              } else if (next === 'history') {
                setWorkspaceMode('history')
                const current = versionsWithCurrent.find((v) => v.is_current)
                setSelectedVersionId(current?.id ?? versionsWithCurrent[0]?.id ?? null)
              }
            }}
          >
            <TabsList>
              <TabsTrigger value="document" className="text-xs">
                Document
              </TabsTrigger>
              <TabsTrigger value="history" className="text-xs">
                Version History ({versionsWithCurrent.length})
              </TabsTrigger>
            </TabsList>
          </Tabs>
        ) : null}
      </div>
    )
  }

  function renderDocumentWorkspace() {
    if (creatingChild) {
      return (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="max-h-2/5 shrink-0 space-y-3 overflow-y-auto border-b border-border p-4">
            <p className="text-sm text-muted-foreground">
              Create a child context inside this {collectionMode === 'append_only' ? 'append-only' : 'keyed'}{' '}
              collection.
            </p>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="grid gap-1">
                <Label>Key {collectionMode === 'keyed' ? '(upsert path segment)' : '(optional)'}</Label>
                <Input value={newItemKey} onChange={(e) => setNewItemKey(e.target.value)} />
              </div>
              <div className="grid gap-1">
                <Label>Title</Label>
                <Input value={newItemTitle} onChange={(e) => setNewItemTitle(e.target.value)} />
              </div>
            </div>
            {editingProperties ? (
              <div className="space-y-3 pt-1">
                <StatBlock label="Properties" onDone={collapsePropertiesEditor} />
                {renderPropertiesSection(true)}
              </div>
            ) : (
              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                <PropertyBadges properties={draftProperties} />
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"
                  onClick={() => setEditingProperties(true)}
                >
                  <PencilIcon className="size-3.5" />
                  <span>Edit properties</span>
                </Button>
              </div>
            )}
          </div>
          <div className="flex min-h-0 flex-1 flex-col gap-2 p-4">
            <Label>Markdown body</Label>
            <Textarea
              className="min-h-0 flex-1 resize-none field-sizing-fixed overflow-auto font-mono text-sm"
              value={draftMarkdown}
              onChange={(e) => setDraftMarkdown(e.target.value)}
            />
          </div>
          <div className="flex shrink-0 flex-col gap-3 border-t border-border bg-card px-4 py-3 sm:flex-row sm:items-end">
            <div className="grid flex-1 gap-1">
              <Label className="text-xs">Change summary</Label>
              <Input value={newItemSummary} onChange={(e) => setNewItemSummary(e.target.value)} />
            </div>
            <Button type="button" disabled={saving} onClick={() => void handleCreateChild()}>
              {saving ? 'Creating…' : 'Create item'}
            </Button>
          </div>
        </div>
      )
    }

    if (!activeDoc) {
      return (
        <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
          Select an item from the collection or create a new one.
        </div>
      )
    }

    if (workspaceMode === 'history') {
      return (
        <div className="flex min-h-0 flex-1 flex-col gap-0 sm:flex-row">
          <ScrollArea className="h-full w-full shrink-0 border-b border-border sm:w-72 sm:border-b-0 sm:border-r">
            <ul className="space-y-1 p-3">
              {versionsWithCurrent.map((ver) => (
                <li key={ver.id}>
                  <button
                    type="button"
                    className={cn(
                      'w-full rounded-md border border-transparent px-2 py-2 text-left text-sm transition-colors hover:bg-muted',
                      selectedVersionId === ver.id && 'border-border bg-muted',
                    )}
                    onClick={() => setSelectedVersionId(ver.id)}
                  >
                    <div className="flex items-center gap-2">
                      <span className="font-medium">v{ver.version_num}</span>
                      {'is_current' in ver && ver.is_current ? (
                        <Badge variant="secondary" className="text-xs">
                          current
                        </Badge>
                      ) : null}
                    </div>
                    <p className="text-xs text-muted-foreground">
                      {ver.actor_type} · {ver.actor_id}
                    </p>
                    {ver.change_summary ? (
                      <p className="mt-1 text-xs leading-snug">{ver.change_summary}</p>
                    ) : null}
                    {ver.created_at ? (
                      <p className="mt-1 text-xs text-muted-foreground">
                        {new Date(ver.created_at).toLocaleString()}
                      </p>
                    ) : null}
                  </button>
                </li>
              ))}
            </ul>
          </ScrollArea>
          <div className="flex min-h-0 flex-1 flex-col">
            {versionLoading ? (
              <p className="p-4 text-sm text-muted-foreground">Loading version…</p>
            ) : versionSnapshot ? (
              <>
                <div className="max-h-2/5 shrink-0 space-y-4 overflow-y-auto p-4 pb-0">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-sm font-medium">Snapshot · v{versionSnapshot.version_num}</p>
                    {editable && !versionSnapshot.is_current ? (
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        disabled={saving}
                        onClick={() =>
                          void handleRevert(versionSnapshot.id, versionSnapshot.version_num)
                        }
                      >
                        Revert to v{versionSnapshot.version_num}
                      </Button>
                    ) : null}
                  </div>
                  <div className="space-y-2">
                    <Label>Properties</Label>
                    <PropertyBadges properties={versionSnapshot.properties} />
                  </div>
                  {versionSnapshot.sources.length ? (
                    <div className="space-y-2">
                      <Label>Sources</Label>
                      <ul className="space-y-2 text-sm">
                        {versionSnapshot.sources.map((src) => (
                          <li key={src.source_version_id} className="rounded-md border border-border p-2">
                            <p className="font-medium">{src.title}</p>
                            <p className="font-mono text-xs text-muted-foreground">{src.path}</p>
                            <p className="text-xs text-muted-foreground">v{src.version_num}</p>
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </div>
                <div className="flex min-h-0 flex-1 flex-col gap-2 p-4">
                  <Label>Markdown body</Label>
                  <pre className="min-h-0 flex-1 overflow-auto whitespace-pre-wrap rounded-md border border-border bg-muted/30 p-3 font-mono text-sm">
                    {versionSnapshot.markdown || '—'}
                  </pre>
                </div>
              </>
            ) : (
              <p className="p-4 text-sm text-muted-foreground">Select a version to inspect.</p>
            )}
          </div>
        </div>
      )
    }

    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {appendOnlyChildFrozen ? (
          <div className="shrink-0 border-b border-border px-4 py-2.5">
            <p className="rounded-md border border-border bg-muted/30 px-3 py-2 text-sm text-muted-foreground">
              This item lives in an append-only collection and is immutable after version 1. Add
              new records with <span className="font-medium text-foreground">+ New Item</span> in the
              left rail.
            </p>
          </div>
        ) : null}
        {editingProperties && editable ? (
          <div className="max-h-2/5 shrink-0 space-y-3 overflow-y-auto border-b border-border p-4">
            <StatBlock label="Properties" onDone={collapsePropertiesEditor} />
            {renderPropertiesSection(true)}
          </div>
        ) : (
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <PropertyBadges properties={draftProperties} />
              {isPropertiesDirty ? (
                <Badge
                  variant="outline"
                  className="border-status-pending/60 text-xs font-normal text-status-pending"
                >
                  Properties modified
                </Badge>
              ) : null}
            </div>
            {editable ? (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                data-testid="context-expand-edit-properties-btn"
                className="h-7 shrink-0 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"
                onClick={() => setEditingProperties(true)}
              >
                <PencilIcon className="size-3.5" />
                <span>Edit properties</span>
              </Button>
            ) : null}
          </div>
        )}
        <div className="flex min-h-0 flex-1 flex-col gap-2 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Label>Markdown body</Label>
            <div className="flex items-center gap-1.5">
              {activeDoc.configure.version_num != null ? (
                <Badge variant="outline" className="text-xs font-normal">
                  v{activeDoc.configure.version_num}
                </Badge>
              ) : null}
              {isDocumentDirty ? (
                <Badge
                  variant="outline"
                  data-testid="context-expand-dirty-badge"
                  className="border-status-pending/60 text-xs font-normal text-status-pending"
                >
                  {activeDoc.configure.version_num != null
                    ? `${isMarkdownDirty && !isPropertiesDirty ? 'Markdown modified' : 'Modified'} from v${activeDoc.configure.version_num}`
                    : 'Unsaved changes'}
                </Badge>
              ) : null}
            </div>
          </div>
          <Textarea
            className={cn(
              'min-h-0 flex-1 resize-none field-sizing-fixed overflow-auto font-mono text-sm',
              isMarkdownDirty && 'border-status-pending/60',
            )}
            value={draftMarkdown}
            onChange={(e) => setDraftMarkdown(e.target.value)}
            readOnly={!editable}
          />
        </div>
        {editable && isDocumentDirty ? (
          <div
            data-testid="context-expand-commit-bar"
            className="flex shrink-0 flex-col gap-3 border-t border-border bg-card px-4 py-3 sm:flex-row sm:items-end"
          >
            <div className="grid flex-1 gap-1">
              <Label className="text-xs">Change summary</Label>
              <Input
                placeholder="Describe what changed"
                value={changeSummary}
                onChange={(e) => setChangeSummary(e.target.value)}
              />
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button
                type="button"
                variant="ghost"
                disabled={saving}
                onClick={resetDocumentDraft}
              >
                Discard changes
              </Button>
              <Button type="button" disabled={saving} onClick={() => void handleCommitVersion()}>
                {saving ? 'Committing…' : 'Commit New Version'}
              </Button>
            </div>
          </div>
        ) : null}
      </div>
    )
  }

  function StatBlock({ label, onDone }: { label: string; onDone?: () => void }) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Label>{label}</Label>
        {editable ? (
          <div className="flex items-center gap-1">
            <Button
              type="button"
              size="sm"
              variant={propertiesMode === 'fields' ? 'secondary' : 'ghost'}
              className="h-7 px-2 text-xs"
              onClick={() => {
                if (propertiesMode === 'json') {
                  try {
                    const parsed = JSON.parse(propertiesJson) as Record<string, unknown>
                    setDraftProperties(parsed)
                  } catch {
                    toast.error('Fix JSON before switching to fields')
                    return
                  }
                }
                setPropertiesMode('fields')
              }}
            >
              Fields
            </Button>
            <Button
              type="button"
              size="sm"
              variant={propertiesMode === 'json' ? 'secondary' : 'ghost'}
              className="h-7 px-2 text-xs"
              onClick={() => {
                setPropertiesJson(JSON.stringify(draftProperties, null, 2))
                setPropertiesMode('json')
              }}
            >
              JSON
            </Button>
            {onDone ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="ml-1 h-7 px-2 text-xs"
                onClick={onDone}
              >
                Done
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>
    )
  }

  function renderPropertiesSection(allowEdit: boolean) {
    if (allowEdit && propertiesMode === 'json') {
      return (
        <Textarea
          className="min-h-40 font-mono text-sm"
          value={propertiesJson}
          onChange={(e) => setPropertiesJson(e.target.value)}
        />
      )
    }
    if (allowEdit) {
      return (
        <PropertiesFieldsEditor properties={draftProperties} onChange={setDraftProperties} />
      )
    }
    return <PropertyBadges properties={draftProperties} />
  }

  const childCount = root?.status?.child_count ?? root?.configure.children.length ?? 0

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        showCloseButton={false}
        className="flex h-[var(--context-dialog-height)] max-h-screen w-full flex-col gap-0 overflow-hidden p-0 sm:max-w-6xl"
      >
        <DialogDescription className="sr-only">
          Expand context properties, markdown body, and version history.
        </DialogDescription>

        {rootLoading ? (
          <div className="flex items-center justify-between gap-3 p-4">
            <DialogTitle className="sr-only">Loading context</DialogTitle>
            <p className="text-sm text-muted-foreground">Loading context…</p>
            {renderCloseButton()}
          </div>
        ) : rootError ? (
          <div className="flex items-center justify-between gap-3 p-4">
            <DialogTitle className="sr-only">Error loading context</DialogTitle>
            <p className="text-sm text-destructive">{rootError}</p>
            {renderCloseButton()}
          </div>
        ) : !root ? null : (
          <div className="flex min-h-0 flex-1 flex-col">
            {isCollection ? (
              <div className="flex min-h-0 flex-1 overflow-hidden">
                <div className="flex w-72 shrink-0 flex-col gap-3 border-r border-border bg-muted/20 p-3">
                  <div className="space-y-1">
                    <p className="text-sm font-medium leading-tight">{root.title}</p>
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant="outline" className="capitalize">
                        {collectionMode === 'append_only' ? 'append only' : 'keyed'}
                      </Badge>
                      <span className="text-xs text-muted-foreground">
                        {childCount} {childCount === 1 ? 'item' : 'items'}
                      </span>
                    </div>
                  </div>
                  <div className="relative">
                    <SearchIcon className="absolute left-2 top-2.5 size-4 text-muted-foreground" />
                    <Input
                      className="pl-8"
                      placeholder="Search items…"
                      value={childSearch}
                      onChange={(e) => setChildSearch(e.target.value)}
                    />
                  </div>
                  <Button type="button" variant="secondary" size="sm" onClick={startNewItem}>
                    <PlusIcon className="size-4" />
                    New Item
                  </Button>
                  <ScrollArea className="min-h-0 flex-1">
                    <ul className="space-y-1 pr-2">
                      {filteredChildren.map((child) => (
                        <li key={child.id}>
                          <button
                            type="button"
                            className={cn(
                              'w-full rounded-md border border-transparent px-2 py-2 text-left text-sm transition-colors hover:bg-muted',
                              selectedChildId === child.id &&
                                !creatingChild &&
                                'border-border bg-muted',
                            )}
                            onClick={() => void handleSelectChild(child.id)}
                          >
                            <p className="font-medium leading-tight">{child.title}</p>
                            <p className="truncate font-mono text-xs text-muted-foreground">
                              {child.path}
                            </p>
                          </button>
                        </li>
                      ))}
                    </ul>
                  </ScrollArea>
                </div>
                <div className="flex min-h-0 min-w-0 flex-1 flex-col">
                  {renderWorkspaceHeader()}
                  {docLoading ? (
                    <p className="p-4 text-sm text-muted-foreground">Loading item…</p>
                  ) : (
                    renderDocumentWorkspace()
                  )}
                </div>
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col">
                {renderWorkspaceHeader()}
                {renderDocumentWorkspace()}
              </div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}