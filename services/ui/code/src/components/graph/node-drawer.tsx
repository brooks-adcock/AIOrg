import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeftIcon,
  BotIcon,
  ChevronRightIcon,
  CompassIcon,
  ExternalLinkIcon,
  FileTextIcon,
  FlagIcon,
  LayersIcon,
  Maximize2Icon,
  MoreHorizontalIcon,
  PlayIcon,
  PlugIcon,
  PowerIcon,
  SparklesIcon,
  SquareIcon,
  Trash2Icon,
  XIcon,
  type LucideIcon,
} from 'lucide-react'
import { toast } from 'sonner'

import { StatusBadge } from '@/components/graph/status-badge'
import {
  TavusConversationEditor,
  embedKeyForAgentSlug,
  tavusEmbedSnippet,
  type VariantConfig,
} from '@/components/graph/sdr-inspector'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import {
  DEPARTMENT_LABEL,
  NODE_KIND_CLASS,
  NODE_KIND_LABEL,
  type CollectionMode,
  type NodeKind,
  type PermissionLevel,
  type RunStatus,
} from '@/lib/graph-types'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

const selectClassName =
  'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50'

const COLLECTION_MODE_LABEL: Record<CollectionMode, string> = {
  append_only: 'Append-only',
  keyed: 'Keyed',
}

const PERMISSION_LABEL: Record<PermissionLevel, string> = {
  minimum: 'Minimum',
  view: 'View',
  edit: 'Edit',
  admin: 'Admin',
}

export type SelectedGraphNode = {
  id: string
  nodeType: 'agent' | 'context'
  kind: NodeKind
  title: string
  slug?: string
  department?: string
}

export type NodeDrawerProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  selectedNode: SelectedGraphNode | null
  previousNode?: SelectedGraphNode | null
  onNavigateBack?: () => void
  onExpandContext: (contextId: string) => void
  onSelectNodeById?: (node: SelectedGraphNode) => void
  chatOpen?: boolean
  refreshNonce?: number
}

type EffectivePermission = PermissionLevel

type ConnectionEndpoint = {
  node_id: string
  node_type: 'context' | 'agent'
  kind: NodeKind | string
  title: string
  department?: string
  slot_name?: string | null
  read_mode?: string
  triggers_run?: boolean
}

type NodeFlag = {
  id: string
  concern: string
  suggested_template_ref?: string | null
  author_type: string
  author_id: string
  addressed: boolean
  addressed_by?: string | null
  addressed_at?: string | null
  created_at?: string
}

type AccessRule = {
  group_id: string
  group_name: string
  swimlane_permission: EffectivePermission
  node_permission: EffectivePermission | null
  effective_permission: EffectivePermission
}

type AgentVersionSummary = {
  id: string
  version_num: number
  model?: string | null
  template_ref?: string | null
  created_at?: string | null
}

type ContextVersionSummary = {
  id: string
  version_num: number
  actor_type: string
  actor_id: string
  change_summary?: string | null
  created_at?: string | null
}

type AgentDetail = {
  id: string
  node_type: 'agent'
  slug: string
  name: string
  description: string
  department: string
  kind: NodeKind
  executor_kind: string
  is_enabled: boolean
  effective_permission: EffectivePermission
  configure: {
    active_version_id: string
    version_num: number
    executor_kind: string
    model?: string | null
    prompt?: string | null
    allow_internet_access: boolean
    template_ref?: string | null
    handler_ref?: string | null
    connection_id?: string | null
    connector_type?: string | null
    config: Record<string, unknown>
    trigger_mode?: string
    debounce_seconds?: number
    read_only?: boolean
    versions: AgentVersionSummary[]
  }
  status: {
    summary_status?: RunStatus | string | null
    runs: Array<{
      id: string
      status: RunStatus
      trigger_reason?: string | null
      attempt_count?: number
      model?: string | null
      input_tokens: number
      output_tokens: number
      cost_usd: string
      status_message?: string | null
      error_message?: string | null
      langfuse_trace_id?: string | null
      nodelet_count: number
      completed_nodelet_count: number
      created_at?: string | null
    }>
    sessions: Array<{
      id: string
      variant_key?: string | null
      external_session_id?: string | null
      status: string
      duration_sec?: number | null
      created_at?: string | null
    }>
  }
  connections: { inputs: ConnectionEndpoint[]; outputs: ConnectionEndpoint[] }
  flags: NodeFlag[]
  access: { effective_permission: EffectivePermission; rules: AccessRule[] }
}

type ContextDetail = {
  id: string
  node_type: 'context'
  node_kind: 'document' | 'guidance' | 'collection'
  collection_mode?: CollectionMode | null
  path: string
  title: string
  description: string
  department: string
  schema_ref?: string | null
  is_enabled: boolean
  effective_permission: EffectivePermission
  configure: {
    properties: Record<string, unknown>
    markdown: string
    current_version_id: string | null
    version_num: number | null
    versions: ContextVersionSummary[]
    children: Array<{
      id: string
      path: string
      title: string
      description?: string
    }>
  }
  status: {
    last_updated_at?: string | null
    version_count: number
    child_count: number
    unreviewed_count: number
    recent_activity: Array<{
      version_num: number
      actor_type: string
      actor_id: string
      change_summary?: string | null
      created_at?: string | null
    }>
  }
  connections: { inputs: ConnectionEndpoint[]; outputs: ConnectionEndpoint[] }
  flags: NodeFlag[]
  access: { effective_permission: EffectivePermission; rules: AccessRule[] }
}

type NodeDetail = AgentDetail | ContextDetail

type CoeditDraft = {
  model: string
  prompt: string
  allow_internet_access: boolean
  template_ref?: string | null
  config?: Record<string, unknown>
}

type TemplateOption = { slug: string; name: string }
type ModelOption = { id: string; label: string }
type SecretOption = { id: string; name: string; masked_hint?: string }

async function parseApiError(res: Response): Promise<string> {
  try {
    const data = (await res.json()) as { detail?: string; error?: string }
    return data.detail || data.error || `HTTP ${res.status}`
  } catch {
    return `HTTP ${res.status}`
  }
}

function canEdit(permission: EffectivePermission): boolean {
  return permission === 'edit' || permission === 'admin'
}

function canAdmin(permission: EffectivePermission): boolean {
  return permission === 'admin'
}

function departmentLabel(department?: string): string {
  if (!department) return 'Unassigned'
  const key = department.toLowerCase()
  return DEPARTMENT_LABEL[key] ?? department
}

function formatPropertyValue(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

const KIND_ICON: Record<NodeKind, LucideIcon> = {
  document: FileTextIcon,
  guidance: CompassIcon,
  collection: LayersIcon,
  'agent-llm': BotIcon,
  'agent-specialist': SparklesIcon,
  connector: PlugIcon,
}

function KindBadge({ kind }: { kind: NodeKind | string }) {
  const nodeKind = (kind in NODE_KIND_LABEL ? kind : 'document') as NodeKind
  const kindClass = NODE_KIND_CLASS[nodeKind]
  return (
    <Badge variant="outline" className={cn('text-xs font-normal', kindClass.text, kindClass.border)}>
      {NODE_KIND_LABEL[nodeKind] ?? kind}
    </Badge>
  )
}

function NodeTypeIdentity({ kind }: { kind: NodeKind }) {
  const kindClass = NODE_KIND_CLASS[kind]
  const Icon = KIND_ICON[kind]
  return (
    <div className="flex min-w-0 items-center gap-2" data-testid="node-drawer-type-header">
      <span className={cn('grid size-6 shrink-0 place-items-center rounded-md bg-muted', kindClass.text)}>
        <Icon className="size-3.5" />
      </span>
      <span className={cn('truncate text-xs font-semibold uppercase tracking-wide', kindClass.text)}>
        {NODE_KIND_LABEL[kind]}
      </span>
    </div>
  )
}

function PermissionBadge({ level }: { level: EffectivePermission }) {
  return (
    <Badge variant="secondary" className="text-xs font-normal">
      {PERMISSION_LABEL[level]}
    </Badge>
  )
}

async function fetchNodeDetail(node: SelectedGraphNode): Promise<NodeDetail | 'forbidden'> {
  const path =
    node.nodeType === 'agent' ? `/v1/agents/${node.id}` : `/v1/contexts/${node.id}`
  const res = await fetch(`${apiBase}${path}`)
  if (res.status === 403) return 'forbidden'
  const data = (await res.json()) as NodeDetail & { detail?: string }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
  return data
}

export function NodeDrawer({
  open,
  onOpenChange,
  selectedNode,
  previousNode = null,
  onNavigateBack,
  onExpandContext,
  onSelectNodeById,
  chatOpen = false,
  refreshNonce = 0,
}: NodeDrawerProps) {
  const queryClient = useQueryClient()
  const [mainTab, setMainTab] = useState('configure')
  const [loading, setLoading] = useState(false)
  const [forbidden, setForbidden] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [detail, setDetail] = useState<NodeDetail | null>(null)
  const [headerTitle, setHeaderTitle] = useState('')
  const [headerDescription, setHeaderDescription] = useState('')
  const [savingHeader, setSavingHeader] = useState(false)
  const [busy, setBusy] = useState(false)

  const [model, setModel] = useState('')
  const [prompt, setPrompt] = useState('')
  const [allowInternet, setAllowInternet] = useState(false)
  const [templateRef, setTemplateRef] = useState<string | null>(null)
  const [coeditInstruction, setCoeditInstruction] = useState('')
  const [coeditDraft, setCoeditDraft] = useState<CoeditDraft | null>(null)
  const [templates, setTemplates] = useState<TemplateOption[]>([])
  const [models, setModels] = useState<ModelOption[]>([])

  const [variantA, setVariantA] = useState<VariantConfig>({})
  const [variantB, setVariantB] = useState<VariantConfig>({})

  const [connectionId, setConnectionId] = useState<string | null>(null)
  const [triggerMode, setTriggerMode] = useState('reactive')
  const [debounceSeconds, setDebounceSeconds] = useState(0)
  const [scheduleCron, setScheduleCron] = useState('')
  const [configJson, setConfigJson] = useState('{}')
  const [secrets, setSecrets] = useState<SecretOption[]>([])

  const [ctxMarkdown, setCtxMarkdown] = useState('')
  const [ctxChangeSummary, setCtxChangeSummary] = useState('')

  const [flagConcern, setFlagConcern] = useState('')
  const [accessDraft, setAccessDraft] = useState<Record<string, EffectivePermission | ''>>({})

  const [inspectVersionId, setInspectVersionId] = useState<string | null>(null)
  const [inspectSnapshot, setInspectSnapshot] = useState<string>('')

  const reloadDetail = useCallback(async () => {
    if (!selectedNode) return
    setLoading(true)
    setError(null)
    setForbidden(false)
    try {
      const data = await fetchNodeDetail(selectedNode)
      if (data === 'forbidden') {
        setDetail(null)
        setForbidden(true)
        return
      }
      setDetail(data)
      if (data.node_type === 'agent') {
        setHeaderTitle(data.name)
        setHeaderDescription(data.description || '')
        const cfg = data.configure
        setModel(cfg.model || 'claude-sonnet-4-6')
        setPrompt(cfg.prompt || '')
        setAllowInternet(cfg.allow_internet_access)
        setTemplateRef(cfg.template_ref ?? null)
        setCoeditDraft(null)
        setConnectionId(cfg.connection_id ?? null)
        setTriggerMode(cfg.trigger_mode || 'reactive')
        setDebounceSeconds(cfg.debounce_seconds ?? 0)
        setScheduleCron('')
        const rawConfig = cfg.config || {}
        setConfigJson(JSON.stringify(rawConfig, null, 2))
        if (cfg.handler_ref === 'specialist.tavus_sdr') {
          const variants = (rawConfig.variants || {}) as Record<string, VariantConfig>
          setVariantA(variants.A || {})
          setVariantB(variants.B || {})
        }
        if (cfg.executor_kind === 'python_connector' && cfg.connector_type) {
          const secretRes = await fetch(
            `${apiBase}/v1/secrets?connector_type=${encodeURIComponent(cfg.connector_type)}`,
          )
          if (secretRes.ok) {
            const secretData = (await secretRes.json()) as { secrets?: SecretOption[] }
            setSecrets(secretData.secrets || [])
          }
        }
      } else {
        setHeaderTitle(data.title)
        setHeaderDescription(data.description || '')
        setCtxMarkdown(data.configure.markdown || '')
        setCtxChangeSummary('')
      }
      const rules: Record<string, EffectivePermission | ''> = {}
      for (const rule of data.access.rules) {
        rules[rule.group_id] = rule.node_permission ?? ''
      }
      setAccessDraft(rules)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [selectedNode])

  useEffect(() => {
    if (!open || !selectedNode) {
      setDetail(null)
      setForbidden(false)
      setError(null)
      return
    }
    setMainTab('configure')
    void reloadDetail()
  }, [open, selectedNode, reloadDetail])

  useEffect(() => {
    if (!open || !selectedNode || refreshNonce === 0) return
    void reloadDetail()
  }, [refreshNonce, open, selectedNode, reloadDetail])

  useEffect(() => {
    if (!open || !detail || detail.node_type !== 'agent' || detail.configure.executor_kind !== 'llm') {
      return
    }
    let cancelled = false
    void (async () => {
      try {
        const [tplRes, modelRes] = await Promise.all([
          fetch(`${apiBase}/v1/templates`),
          fetch(`${apiBase}/v1/models`),
        ])
        if (cancelled) return
        if (tplRes.ok) {
          const tplData = (await tplRes.json()) as { templates?: TemplateOption[] }
          setTemplates(tplData.templates || [])
        }
        if (modelRes.ok) {
          const modelData = (await modelRes.json()) as { models?: ModelOption[] }
          setModels(modelData.models || [])
        }
      } catch {
        // Optional metadata for configure tab.
      }
    })()
    return () => {
      cancelled = true
    }
  }, [open, detail])

  const effectivePermission = detail?.effective_permission ?? 'minimum'
  const displayKind: NodeKind = useMemo(() => {
    if (!detail) return selectedNode?.kind ?? 'document'
    if (detail.node_type === 'agent') return detail.kind
    if (detail.node_kind === 'document') return 'document'
    if (detail.node_kind === 'guidance') return 'guidance'
    return 'collection'
  }, [detail, selectedNode])

  const openFlagCount = useMemo(
    () => (detail?.flags || []).filter((f) => !f.addressed).length,
    [detail],
  )

  const isSupervisor = useMemo(() => {
    if (!detail || detail.node_type !== 'agent') return false
    return (
      detail.slug === 'agent-supervisor' ||
      detail.configure.handler_ref === 'specialist.agent_supervisor' ||
      Boolean(detail.configure.read_only)
    )
  }, [detail])

  const isUnboundConnector = useMemo(() => {
    if (detail?.node_type !== 'agent') return false
    if (detail.configure.executor_kind !== 'python_connector') return false
    return !detail.configure.connection_id
  }, [detail])

  const connectorEnableBlockedReason =
    isUnboundConnector && detail?.node_type === 'agent' && !detail.is_enabled
      ? 'Connection secret required — bind a secret in Configure before turning this connector on.'
      : null

  async function invalidateGraph() {
    await queryClient.invalidateQueries({ queryKey: ['graph'] })
  }

  async function saveHeader() {
    if (!detail || !selectedNode || !canEdit(effectivePermission)) return
    setSavingHeader(true)
    setError(null)
    try {
      const body =
        selectedNode.nodeType === 'agent'
          ? { name: headerTitle.trim(), description: headerDescription }
          : { title: headerTitle.trim(), description: headerDescription }
      const res = await fetch(
        `${apiBase}${selectedNode.nodeType === 'agent' ? `/v1/agents/${detail.id}` : `/v1/contexts/${detail.id}`}`,
        {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        },
      )
      if (!res.ok) throw new Error(await parseApiError(res))
      await reloadDetail()
      toast.success('Saved node details')
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err)
      setError(message)
      toast.error(message)
    } finally {
      setSavingHeader(false)
    }
  }

  async function toggleEnabled(next: boolean) {
    if (!detail || !selectedNode || !canAdmin(effectivePermission)) return
    setBusy(true)
    try {
      const res = await fetch(
        `${apiBase}${selectedNode.nodeType === 'agent' ? `/v1/agents/${detail.id}` : `/v1/contexts/${detail.id}`}`,
        {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ is_enabled: next }),
        },
      )
      if (!res.ok) throw new Error(await parseApiError(res))
      await reloadDetail()
      await invalidateGraph()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function deleteNode() {
    if (!detail || !selectedNode || !canAdmin(effectivePermission)) return
    if (!window.confirm('Delete this node? Connected agents may mint new versions when edges detach.')) {
      return
    }
    setBusy(true)
    try {
      const res = await fetch(
        `${apiBase}${selectedNode.nodeType === 'agent' ? `/v1/agents/${detail.id}` : `/v1/contexts/${detail.id}`}`,
        { method: 'DELETE' },
      )
      if (!res.ok) throw new Error(await parseApiError(res))
      await invalidateGraph()
      onOpenChange(false)
      toast.success('Node deleted')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function generateCoeditDraft() {
    if (!detail || detail.node_type !== 'agent' || !canEdit(effectivePermission)) return
    setBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/agents/${detail.id}/coedit`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          instruction: coeditInstruction,
          template_slug: templateRef,
          current_prompt: coeditDraft?.prompt ?? prompt,
          current_model: coeditDraft?.model ?? model,
          current_allow_internet_access: coeditDraft?.allow_internet_access ?? allowInternet,
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      const data = (await res.json()) as { draft: CoeditDraft }
      setCoeditDraft(data.draft)
      setModel(data.draft.model)
      setPrompt(data.draft.prompt)
      setAllowInternet(data.draft.allow_internet_access)
      setTemplateRef(data.draft.template_ref ?? null)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function saveAgentVersion(extra?: Record<string, unknown>) {
    if (!detail || detail.node_type !== 'agent' || !canEdit(effectivePermission)) return
    setBusy(true)
    try {
      let parsedConfig: Record<string, unknown> | undefined
      if (detail.configure.handler_ref === 'specialist.tavus_sdr') {
        parsedConfig = {
          ...(detail.configure.config || {}),
          variants: { A: variantA, B: variantB },
        }
      } else if (detail.configure.executor_kind === 'python_connector') {
        parsedConfig = JSON.parse(configJson) as Record<string, unknown>
      }
      const body = {
        model,
        prompt,
        allow_internet_access: allowInternet,
        template_ref: templateRef,
        connection_id: connectionId,
        trigger_mode: triggerMode,
        debounce_seconds: debounceSeconds,
        schedule_cron: scheduleCron || undefined,
        config: parsedConfig,
        ...extra,
      }
      const res = await fetch(`${apiBase}/v1/agents/${detail.id}/versions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      setCoeditDraft(null)
      await reloadDetail()
      await invalidateGraph()
      toast.success('Saved new version')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function saveContextVersion() {
    if (!detail || detail.node_type !== 'context' || !canEdit(effectivePermission)) return
    if (detail.node_kind === 'collection') return
    setBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/contexts/${detail.id}/versions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          markdown: ctxMarkdown,
          properties: detail.configure.properties,
          change_summary: ctxChangeSummary || 'Updated from node drawer',
          actor_type: 'human',
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await reloadDetail()
      toast.success('Saved new context version')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function inspectAgentVersion(versionId: string) {
    if (!detail || detail.node_type !== 'agent') return
    setInspectVersionId(versionId)
    setInspectSnapshot('Loading…')
    try {
      const res = await fetch(`${apiBase}/v1/agents/${detail.id}/versions/${versionId}`)
      if (!res.ok) throw new Error(await parseApiError(res))
      const snap = await res.json()
      setInspectSnapshot(JSON.stringify(snap, null, 2))
    } catch (err) {
      setInspectSnapshot(err instanceof Error ? err.message : String(err))
    }
  }

  async function revertAgentVersion(versionId: string, versionNum: number) {
    if (!detail || detail.node_type !== 'agent' || !canEdit(effectivePermission)) return
    setBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/agents/${detail.id}/versions/${versionId}/revert`, {
        method: 'POST',
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await reloadDetail()
      await invalidateGraph()
      toast.success(`Reverted to v${versionNum}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function inspectContextVersion(versionId: string) {
    if (!detail || detail.node_type !== 'context') return
    setInspectVersionId(versionId)
    setInspectSnapshot('Loading…')
    try {
      const res = await fetch(`${apiBase}/v1/contexts/${detail.id}/versions/${versionId}`)
      if (!res.ok) throw new Error(await parseApiError(res))
      const snap = await res.json()
      setInspectSnapshot(JSON.stringify(snap, null, 2))
    } catch (err) {
      setInspectSnapshot(err instanceof Error ? err.message : String(err))
    }
  }

  async function revertContextVersion(versionId: string, versionNum: number) {
    if (!detail || detail.node_type !== 'context' || !canEdit(effectivePermission)) return
    setBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/contexts/${detail.id}/versions/${versionId}/revert`, {
        method: 'POST',
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await reloadDetail()
      toast.success(`Reverted to v${versionNum}`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function raiseFlag() {
    if (!detail || !selectedNode || !canEdit(effectivePermission) || !flagConcern.trim()) return
    setBusy(true)
    try {
      const body =
        selectedNode.nodeType === 'agent'
          ? { agent_id: detail.id, concern: flagConcern.trim() }
          : { context_id: detail.id, concern: flagConcern.trim() }
      const res = await fetch(`${apiBase}/v1/flags`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      setFlagConcern('')
      await reloadDetail()
      await invalidateGraph()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function addressFlag(flagId: string) {
    if (!canEdit(effectivePermission)) return
    setBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/flags/${flagId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ addressed: true }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await reloadDetail()
      await invalidateGraph()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  async function saveAccess() {
    if (!detail || !selectedNode || !canAdmin(effectivePermission)) return
    setBusy(true)
    try {
      const overrides = Object.entries(accessDraft).map(([group_id, permission_level]) => ({
        group_id,
        permission_level: permission_level === '' ? null : permission_level,
      }))
      const res = await fetch(
        `${apiBase}${selectedNode.nodeType === 'agent' ? `/v1/agents/${detail.id}/access` : `/v1/contexts/${detail.id}/access`}`,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ overrides }),
        },
      )
      if (!res.ok) throw new Error(await parseApiError(res))
      await reloadDetail()
      toast.success('Access rules saved')
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  function renderConnectionList(rows: ConnectionEndpoint[], emptyLabel: string) {
    if (!rows.length) {
      return <p className="text-xs text-muted-foreground">{emptyLabel}</p>
    }
    return (
      <div className="space-y-2">
        {rows.map((row) => {
          const content = (
            <>
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <KindBadge kind={row.kind} />
                  <span className="truncate text-sm font-medium">{row.title}</span>
                </div>
                <p className="text-xs text-muted-foreground">
                  {departmentLabel(row.department)}
                  {row.slot_name ? ` · ${row.slot_name}` : ''}
                  {row.read_mode ? ` · ${row.read_mode}` : ''}
                </p>
              </div>
              {onSelectNodeById ? (
                <ChevronRightIcon className="size-4 shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-foreground" />
              ) : null}
            </>
          )

          if (!onSelectNodeById) {
            return (
              <div
                key={`${row.node_type}-${row.node_id}-${row.slot_name || ''}`}
                className="flex items-center justify-between gap-2 rounded-md border border-border p-2.5"
              >
                {content}
              </div>
            )
          }

          return (
            <button
              key={`${row.node_type}-${row.node_id}-${row.slot_name || ''}`}
              type="button"
              data-testid="connection-row-btn"
              className="group flex w-full items-center justify-between gap-2 rounded-md border border-border p-2.5 text-left transition-colors hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              onClick={() =>
                onSelectNodeById({
                  id: row.node_id,
                  nodeType: row.node_type,
                  kind: (row.kind in NODE_KIND_LABEL ? row.kind : 'document') as NodeKind,
                  title: row.title,
                  department: row.department,
                })
              }
            >
              {content}
            </button>
          )
        })}
      </div>
    )
  }

  const collectionMode =
    detail?.node_type === 'context' && detail.node_kind === 'collection'
      ? detail.collection_mode
      : null

  const savedHeaderTitle = detail
    ? detail.node_type === 'agent'
      ? detail.name
      : detail.title
    : (selectedNode?.title ?? '')
  const savedHeaderDescription = detail?.description || ''
  const isHeaderDirty =
    Boolean(detail) &&
    (headerTitle.trim() !== savedHeaderTitle.trim() || headerDescription !== savedHeaderDescription)

  function resetHeader() {
    setHeaderTitle(savedHeaderTitle)
    setHeaderDescription(savedHeaderDescription)
  }

  function resetAgentConfig() {
    if (!detail || detail.node_type !== 'agent') return
    const cfg = detail.configure
    setModel(cfg.model || 'claude-sonnet-4-6')
    setPrompt(cfg.prompt || '')
    setAllowInternet(cfg.allow_internet_access)
    setTemplateRef(cfg.template_ref ?? null)
    setCoeditDraft(null)
    setConnectionId(cfg.connection_id ?? null)
    setTriggerMode(cfg.trigger_mode || 'reactive')
    setDebounceSeconds(cfg.debounce_seconds ?? 0)
    setScheduleCron('')
    const rawConfig = cfg.config || {}
    setConfigJson(JSON.stringify(rawConfig, null, 2))
    if (cfg.handler_ref === 'specialist.tavus_sdr') {
      const variants = (rawConfig.variants || {}) as Record<string, VariantConfig>
      setVariantA(variants.A || {})
      setVariantB(variants.B || {})
    }
  }

  function resetContextConfig() {
    if (!detail || detail.node_type !== 'context') return
    setCtxMarkdown(detail.configure.markdown || '')
    setCtxChangeSummary('')
  }

  const preserveOnOutsideEvent = (e: Event) => {
    if (chatOpen) {
      e.preventDefault()
      return
    }
    const target = e.target
    if (
      target instanceof Element &&
      target.closest(
        'header, [data-testid="chat-sidebar"], [data-slot="dropdown-menu-content"], [data-radix-popper-content-wrapper]',
      )
    ) {
      e.preventDefault()
    }
  }

  const displayDepartment = detail?.department ?? selectedNode?.department

  return (
    <Sheet open={open} onOpenChange={onOpenChange} modal={false}>
      <SheetContent
        data-testid="node-drawer-content"
        showOverlay={false}
        showCloseButton={false}
        onInteractOutside={preserveOnOutsideEvent}
        onPointerDownOutside={preserveOnOutsideEvent}
        className={cn(
          'top-14 flex h-[calc(100dvh-3.5rem)] w-full flex-col gap-0 overflow-hidden p-0 sm:max-w-xl',
          chatOpen && 'right-[var(--chat-sidebar-width)]',
        )}
      >
        <SheetHeader className="sr-only">
          <SheetTitle>{selectedNode?.title ?? 'Node'}</SheetTitle>
          <SheetDescription>Configure and inspect the selected graph node.</SheetDescription>
        </SheetHeader>

        {open && selectedNode ? (
          <>
            <div className="shrink-0 space-y-3 border-b border-border bg-card px-4 py-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  {previousNode && onNavigateBack ? (
                    <>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        data-testid="node-drawer-back-btn"
                        aria-label={`Back to ${previousNode.title}`}
                        title={`Back to ${previousNode.title}`}
                        className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"
                        onClick={onNavigateBack}
                      >
                        <ArrowLeftIcon className="size-3.5" />
                        <span>Back</span>
                      </Button>
                      <Separator orientation="vertical" className="h-4" />
                    </>
                  ) : null}
                  {selectedNode.nodeType === 'context' && !forbidden ? (
                    <>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        data-testid="node-drawer-expand-btn"
                        aria-label="Expand full view"
                        title="Expand full view"
                        className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"
                        onClick={() => onExpandContext(detail?.id ?? selectedNode.id)}
                      >
                        <Maximize2Icon className="size-3.5" />
                        <span>Expand</span>
                      </Button>
                      <Separator orientation="vertical" className="h-4" />
                    </>
                  ) : null}
                  <NodeTypeIdentity kind={displayKind} />
                  {displayDepartment ? (
                    <Badge
                      variant="outline"
                      data-testid="node-drawer-department"
                      className="text-xs font-normal text-muted-foreground"
                    >
                      {departmentLabel(displayDepartment)}
                    </Badge>
                  ) : null}
                  {collectionMode ? (
                    <Badge variant="secondary" className="text-xs font-normal">
                      {COLLECTION_MODE_LABEL[collectionMode]}
                    </Badge>
                  ) : null}
                  {openFlagCount > 0 ? (
                    <Badge variant="destructive" className="gap-1 text-xs">
                      <FlagIcon className="size-3" />
                      {openFlagCount} open
                    </Badge>
                  ) : null}
                </div>

                <div className="flex shrink-0 items-center gap-1">
                  {!forbidden && detail && canAdmin(effectivePermission) ? (
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          data-testid="node-drawer-actions-btn"
                          aria-label="Node actions"
                          className="size-7 text-muted-foreground hover:text-foreground"
                        >
                          <MoreHorizontalIcon className="size-4" />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem
                          disabled={busy || Boolean(connectorEnableBlockedReason)}
                          title={connectorEnableBlockedReason ?? undefined}
                          onSelect={() => void toggleEnabled(!detail.is_enabled)}
                        >
                          <PowerIcon className="size-4" />
                          <span>{detail.is_enabled ? 'Turn off' : 'Turn on'}</span>
                        </DropdownMenuItem>
                        {!isSupervisor ? (
                          <>
                            <DropdownMenuSeparator />
                            <DropdownMenuItem
                              variant="destructive"
                              disabled={busy}
                              onSelect={() => void deleteNode()}
                            >
                              <Trash2Icon className="size-4" />
                              <span>Delete node</span>
                            </DropdownMenuItem>
                          </>
                        ) : null}
                      </DropdownMenuContent>
                    </DropdownMenu>
                  ) : null}
                  <SheetClose asChild>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      data-testid="node-drawer-close-btn"
                      className="size-7 text-muted-foreground hover:text-foreground"
                    >
                      <XIcon className="size-4" />
                      <span className="sr-only">Close</span>
                    </Button>
                  </SheetClose>
                </div>
              </div>

              {forbidden ? (
                <div className="rounded-lg border border-border bg-muted/40 p-4">
                  <p className="text-sm font-medium">Restricted access</p>
                  <p className="mt-1 text-sm text-muted-foreground">
                    You have <span className="font-medium">minimum</span> permission on this node. Ask a
                    swimlane admin to grant view access or open the node from a shared department.
                  </p>
                </div>
              ) : (
                <DrawerHeaderFields
                  canEdit={canEdit(effectivePermission)}
                  canAdmin={canAdmin(effectivePermission)}
                  title={headerTitle}
                  description={headerDescription}
                  isDirty={isHeaderDirty}
                  isEnabled={detail?.is_enabled ?? true}
                  busy={busy || savingHeader}
                  savingHeader={savingHeader}
                  isUnboundConnector={isUnboundConnector}
                  enableBlockedReason={connectorEnableBlockedReason}
                  onTitleChange={setHeaderTitle}
                  onDescriptionChange={setHeaderDescription}
                  onSave={saveHeader}
                  onReset={resetHeader}
                  onToggleEnabled={toggleEnabled}
                  titleLabel={selectedNode.nodeType === 'agent' ? 'Name' : 'Title'}
                />
              )}
            </div>

            {!forbidden ? (
              <div className="flex min-h-0 flex-1 flex-col">
                {loading ? (
                  <p className="p-4 text-sm text-muted-foreground">Loading node…</p>
                ) : error ? (
                  <p className="p-4 text-sm text-destructive">{error}</p>
                ) : detail ? (
                  <Tabs value={mainTab} onValueChange={setMainTab} className="flex min-h-0 flex-1 flex-col">
                    <div className="shrink-0 border-b border-border px-4 pt-2">
                      <TabsList className="w-full">
                        <TabsTrigger value="configure" className="flex-1 text-xs">
                          Configure
                        </TabsTrigger>
                        <TabsTrigger value="status" className="flex-1 text-xs">
                          Status
                        </TabsTrigger>
                        <TabsTrigger value="connections" className="flex-1 text-xs">
                          Connections
                        </TabsTrigger>
                        <TabsTrigger value="flags" className="flex-1 text-xs">
                          Flags
                        </TabsTrigger>
                        <TabsTrigger value="access" className="flex-1 text-xs">
                          Access
                        </TabsTrigger>
                      </TabsList>
                    </div>

                    <ScrollArea className="min-h-0 flex-1">
                      <div className="space-y-4 p-4">
                        <TabsContent value="configure" className="mt-0 space-y-4">
                          {detail.node_type === 'agent' ? (
                            <AgentConfigureTab
                              detail={detail}
                              canEdit={canEdit(effectivePermission)}
                              busy={busy}
                              model={model}
                              prompt={prompt}
                              allowInternet={allowInternet}
                              templateRef={templateRef}
                              coeditInstruction={coeditInstruction}
                              coeditDraft={coeditDraft}
                              templates={templates}
                              models={models}
                              variantA={variantA}
                              variantB={variantB}
                              connectionId={connectionId}
                              triggerMode={triggerMode}
                              debounceSeconds={debounceSeconds}
                              scheduleCron={scheduleCron}
                              configJson={configJson}
                              secrets={secrets}
                              inspectVersionId={inspectVersionId}
                              inspectSnapshot={inspectSnapshot}
                              onModelChange={setModel}
                              onPromptChange={setPrompt}
                              onAllowInternetChange={setAllowInternet}
                              onTemplateRefChange={setTemplateRef}
                              onCoeditInstructionChange={setCoeditInstruction}
                              onVariantAChange={setVariantA}
                              onVariantBChange={setVariantB}
                              onConnectionIdChange={setConnectionId}
                              onTriggerModeChange={setTriggerMode}
                              onDebounceSecondsChange={setDebounceSeconds}
                              onScheduleCronChange={setScheduleCron}
                              onConfigJsonChange={setConfigJson}
                              onDiscardDraft={() => setCoeditDraft(null)}
                              onResetConfig={resetAgentConfig}
                              onGenerateDraft={generateCoeditDraft}
                              onSaveVersion={() => void saveAgentVersion()}
                              onInspectVersion={inspectAgentVersion}
                              onRevertVersion={revertAgentVersion}
                            />
                          ) : (
                            <ContextConfigureTab
                              detail={detail}
                              canEdit={canEdit(effectivePermission)}
                              busy={busy}
                              markdown={ctxMarkdown}
                              changeSummary={ctxChangeSummary}
                              inspectVersionId={inspectVersionId}
                              inspectSnapshot={inspectSnapshot}
                              onMarkdownChange={setCtxMarkdown}
                              onChangeSummaryChange={setCtxChangeSummary}
                              onResetConfig={resetContextConfig}
                              onExpandChild={onExpandContext}
                              onSaveVersion={() => void saveContextVersion()}
                              onInspectVersion={inspectContextVersion}
                              onRevertVersion={revertContextVersion}
                            />
                          )}
                        </TabsContent>

                        <TabsContent value="status" className="mt-0 space-y-4">
                          {detail.node_type === 'agent' ? (
                            <AgentStatusTab
                              detail={detail}
                              openFlagCount={openFlagCount}
                              onRefresh={async () => {
                                await reloadDetail()
                                await invalidateGraph()
                              }}
                            />
                          ) : (
                            <ContextStatusTab detail={detail} />
                          )}
                        </TabsContent>

                        <TabsContent value="connections" className="mt-0 space-y-4">
                          {detail.node_type === 'agent' && isSupervisor ? (
                            <ReadOnlyNotice
                              title="Omniscient Supervision (no explicit edges)"
                              body="Agent Supervisor automatically monitors prompts, configurations, runs, conversations, meetings, CRM state, and guidance across the entire organization without explicit graph connections."
                            />
                          ) : detail.node_type === 'agent' ? (
                            <>
                              <section className="space-y-2">
                                <h3 className="text-sm font-medium">Inputs (Upstream Contexts Read)</h3>
                                {renderConnectionList(
                                  detail.connections.inputs,
                                  'No upstream contexts.',
                                )}
                              </section>
                              <section className="space-y-2">
                                <h3 className="text-sm font-medium">
                                  Outputs (Downstream Contexts &amp; Tool Handoffs)
                                </h3>
                                {renderConnectionList(
                                  detail.connections.outputs,
                                  'No downstream targets.',
                                )}
                              </section>
                            </>
                          ) : (
                            <>
                              <section className="space-y-2">
                                <h3 className="text-sm font-medium">Inputs (Upstream Writer Agents)</h3>
                                {detail.node_kind === 'guidance' ? (
                                  <p className="text-xs text-muted-foreground">
                                    None — guidance contexts are human-authored.
                                  </p>
                                ) : (
                                  renderConnectionList(
                                    detail.connections.inputs,
                                    'No writer agents.',
                                  )
                                )}
                              </section>
                              <section className="space-y-2">
                                <h3 className="text-sm font-medium">Outputs (Downstream Reader Agents)</h3>
                                {renderConnectionList(
                                  detail.connections.outputs,
                                  'No reader agents.',
                                )}
                              </section>
                            </>
                          )}
                        </TabsContent>

                        <TabsContent value="flags" className="mt-0 space-y-4">
                          <FlagsTab
                            flags={detail.flags}
                            canEdit={canEdit(effectivePermission)}
                            busy={busy}
                            concern={flagConcern}
                            onConcernChange={setFlagConcern}
                            onRaise={() => void raiseFlag()}
                            onAddress={(id) => void addressFlag(id)}
                          />
                        </TabsContent>

                        <TabsContent value="access" className="mt-0 space-y-4">
                          <AccessTab
                            department={detail.department}
                            effectivePermission={effectivePermission}
                            rules={detail.access.rules}
                            accessDraft={accessDraft}
                            canAdmin={canAdmin(effectivePermission)}
                            busy={busy}
                            onDraftChange={(groupId, value) =>
                              setAccessDraft((prev) => ({ ...prev, [groupId]: value }))
                            }
                            onSave={() => void saveAccess()}
                          />
                        </TabsContent>
                      </div>
                    </ScrollArea>
                  </Tabs>
                ) : null}
              </div>
            ) : null}
          </>
        ) : null}
      </SheetContent>
    </Sheet>
  )
}

function DrawerHeaderFields(props: {
  canEdit: boolean
  canAdmin: boolean
  title: string
  description: string
  isDirty: boolean
  isEnabled: boolean
  busy: boolean
  savingHeader?: boolean
  titleLabel: string
  isUnboundConnector?: boolean
  enableBlockedReason?: string | null
  onTitleChange: (v: string) => void
  onDescriptionChange: (v: string) => void
  onSave: () => void
  onReset: () => void
  onToggleEnabled: (next: boolean) => void
}) {
  return (
    <div className="space-y-2">
      {!props.isEnabled ? (
        <div
          data-testid="node-drawer-off-banner"
          className="flex items-center justify-between gap-3 rounded-lg border border-status-off/60 bg-muted/70 px-3 py-2"
        >
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="inline-block size-2.5 shrink-0 rounded-full bg-status-off" />
            <div className="min-w-0">
              <p className="text-xs font-semibold uppercase tracking-wide text-foreground">
                Node is turned off
              </p>
              <p className="text-xs text-muted-foreground">
                {props.isUnboundConnector
                  ? 'Connection secret required — bind a secret in Configure and save a new version to turn this connector on.'
                  : 'Execution and downstream triggers are paused while this node is off.'}
              </p>
            </div>
          </div>
          {props.canAdmin ? (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="shrink-0"
              disabled={props.busy || Boolean(props.enableBlockedReason)}
              title={props.enableBlockedReason ?? undefined}
              onClick={() => props.onToggleEnabled(true)}
            >
              Turn on
            </Button>
          ) : null}
        </div>
      ) : props.isUnboundConnector ? (
        <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-3">
          <p className="text-sm font-medium text-destructive">Connection secret required</p>
          <p className="mt-1 text-sm text-muted-foreground">
            Bind a secret in Configure, then save a new version before turning this connector on.
          </p>
        </div>
      ) : null}

      <div className="space-y-1">
        <Label htmlFor="node-drawer-title-input" className="sr-only">
          {props.titleLabel}
        </Label>
        {props.canEdit ? (
          <input
            id="node-drawer-title-input"
            type="text"
            aria-label={props.titleLabel}
            value={props.title}
            disabled={props.busy}
            placeholder={`Add ${props.titleLabel.toLowerCase()}…`}
            onChange={(e) => props.onTitleChange(e.target.value)}
            className="w-full rounded-md border border-transparent bg-transparent px-2 py-1 -mx-2 text-lg font-semibold leading-snug text-foreground transition-colors hover:border-border/60 hover:bg-muted/40 focus-visible:border-input focus-visible:bg-background focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50"
          />
        ) : (
          <h2 className="text-lg font-semibold leading-snug text-foreground">{props.title}</h2>
        )}

        <Label htmlFor="node-drawer-description-input" className="sr-only">
          Description
        </Label>
        {props.canEdit ? (
          <textarea
            id="node-drawer-description-input"
            aria-label="Description"
            rows={2}
            value={props.description}
            disabled={props.busy}
            placeholder="Add a description…"
            onChange={(e) => props.onDescriptionChange(e.target.value)}
            className="w-full resize-none rounded-md border border-transparent bg-transparent px-2 py-1 -mx-2 text-sm leading-snug text-muted-foreground transition-colors hover:border-border/60 hover:bg-muted/40 focus-visible:border-input focus-visible:bg-background focus-visible:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50"
          />
        ) : props.description ? (
          <p className="text-sm leading-snug text-muted-foreground">{props.description}</p>
        ) : null}
      </div>

      {props.canEdit && props.isDirty ? (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <Button
            type="button"
            size="sm"
            disabled={props.busy || !props.title.trim()}
            onClick={props.onSave}
          >
            {props.savingHeader ? 'Saving…' : 'Save details'}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={props.busy}
            onClick={props.onReset}
          >
            Cancel
          </Button>
        </div>
      ) : null}
    </div>
  )
}

function VersionHistorySection({
  versions,
  activeVersionId,
  canEdit,
  busy,
  inspectVersionId,
  inspectSnapshot,
  onInspect,
  onRevert,
}: {
  versions: Array<{ id: string; version_num: number; label?: string }>
  activeVersionId?: string | null
  canEdit: boolean
  busy: boolean
  inspectVersionId: string | null
  inspectSnapshot: string
  onInspect: (id: string) => void
  onRevert: (id: string, versionNum: number) => void
}) {
  if (!versions.length) return null
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-medium">Version history</h3>
      <div className="space-y-2">
        {versions.map((ver) => {
          const active = activeVersionId === ver.id
          return (
            <div key={ver.id} className="rounded-md border border-border p-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h4 className="text-sm font-medium">
                  v{ver.version_num}
                  {active ? (
                    <Badge variant="secondary" className="ml-2 text-xs">
                      active
                    </Badge>
                  ) : null}
                </h4>
                <div className="flex gap-1">
                  <Button type="button" size="sm" variant="outline" onClick={() => onInspect(ver.id)}>
                    Inspect
                  </Button>
                  {canEdit && !active ? (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => onRevert(ver.id, ver.version_num)}
                    >
                      Revert to v{ver.version_num}
                    </Button>
                  ) : null}
                </div>
              </div>
              {ver.label ? <p className="mt-1 text-xs text-muted-foreground">{ver.label}</p> : null}
            </div>
          )
        })}
      </div>
      {inspectVersionId ? (
        <Textarea readOnly className="min-h-32 font-mono text-xs" value={inspectSnapshot} />
      ) : null}
    </section>
  )
}

function AgentConfigureTab(props: {
  detail: AgentDetail
  canEdit: boolean
  busy: boolean
  model: string
  prompt: string
  allowInternet: boolean
  templateRef: string | null
  coeditInstruction: string
  coeditDraft: CoeditDraft | null
  templates: TemplateOption[]
  models: ModelOption[]
  variantA: VariantConfig
  variantB: VariantConfig
  connectionId: string | null
  triggerMode: string
  debounceSeconds: number
  scheduleCron: string
  configJson: string
  secrets: SecretOption[]
  inspectVersionId: string | null
  inspectSnapshot: string
  onModelChange: (v: string) => void
  onPromptChange: (v: string) => void
  onAllowInternetChange: (v: boolean) => void
  onTemplateRefChange: (v: string | null) => void
  onCoeditInstructionChange: (v: string) => void
  onVariantAChange: (v: VariantConfig) => void
  onVariantBChange: (v: VariantConfig) => void
  onConnectionIdChange: (v: string | null) => void
  onTriggerModeChange: (v: string) => void
  onDebounceSecondsChange: (v: number) => void
  onScheduleCronChange: (v: string) => void
  onConfigJsonChange: (v: string) => void
  onDiscardDraft: () => void
  onResetConfig: () => void
  onGenerateDraft: () => void
  onSaveVersion: () => void
  onInspectVersion: (id: string) => void
  onRevertVersion: (id: string, versionNum: number) => void
}) {
  const cfg = props.detail.configure
  const nextVersion = cfg.version_num + 1

  if (cfg.read_only) {
    return (
      <ReadOnlyNotice
        title="Agent Supervisor (read-only)"
        body="The Agent Supervisor continuously audits node runs and raises Red Flags. Its prompt and runtime configuration are not user-editable."
      />
    )
  }

  if (cfg.handler_ref === 'specialist.tavus_sdr') {
    const embedKey = embedKeyForAgentSlug(props.detail.slug)
    const savedVariants = ((cfg.config || {}).variants || {}) as Record<string, VariantConfig>
    const isTavusDirty =
      JSON.stringify(props.variantA) !== JSON.stringify(savedVariants.A || {}) ||
      JSON.stringify(props.variantB) !== JSON.stringify(savedVariants.B || {})

    return (
      <div className="space-y-4">
        <TavusConversationEditor
          variantA={props.variantA}
          variantB={props.variantB}
          onVariantAChange={props.onVariantAChange}
          onVariantBChange={props.onVariantBChange}
          disabled={!props.canEdit || props.busy}
        />
        <div className="space-y-2">
          <Label>Embed snippet</Label>
          <Textarea readOnly value={tavusEmbedSnippet(embedKey)} className="min-h-24 font-mono text-xs" />
        </div>
        {props.canEdit && isTavusDirty ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" disabled={props.busy} onClick={props.onSaveVersion}>
              Save new version
            </Button>
            <Button type="button" variant="ghost" disabled={props.busy} onClick={props.onResetConfig}>
              Discard changes
            </Button>
          </div>
        ) : null}
        <VersionHistorySection
          versions={cfg.versions.map((v) => ({
            id: v.id,
            version_num: v.version_num,
            label: [v.model, v.template_ref, v.created_at].filter(Boolean).join(' · '),
          }))}
          activeVersionId={cfg.active_version_id}
          canEdit={props.canEdit}
          busy={props.busy}
          inspectVersionId={props.inspectVersionId}
          inspectSnapshot={props.inspectSnapshot}
          onInspect={props.onInspectVersion}
          onRevert={props.onRevertVersion}
        />
      </div>
    )
  }

  if (cfg.executor_kind === 'python_connector') {
    const savedConnectionId = cfg.connection_id ?? null
    const savedTriggerMode = cfg.trigger_mode || 'reactive'
    const savedDebounce = cfg.debounce_seconds ?? 0
    const savedConfigJson = JSON.stringify(cfg.config || {}, null, 2)
    const isConnectorDirty =
      (props.connectionId ?? null) !== savedConnectionId ||
      props.triggerMode !== savedTriggerMode ||
      props.debounceSeconds !== savedDebounce ||
      props.scheduleCron.trim() !== '' ||
      props.configJson !== savedConfigJson

    return (
      <div className="space-y-4">
        {cfg.connector_type ? (
          <Badge variant="outline" className="text-xs">
            Provider · {cfg.connector_type}
          </Badge>
        ) : null}
        <div className="grid gap-2">
          <Label>Connection secret</Label>
          {!props.connectionId ? (
            <p className="text-sm text-muted-foreground">
              Select a connection secret and click <span className="font-medium">Save new version</span> to
              unlock turning this connector on.
            </p>
          ) : null}
          <select
            className={selectClassName}
            disabled={!props.canEdit || props.busy}
            value={props.connectionId || ''}
            onChange={(e) => props.onConnectionIdChange(e.target.value || null)}
          >
            <option value="">Select secret…</option>
            {props.secrets.map((secret) => (
              <option key={secret.id} value={secret.id}>
                {secret.name}
                {secret.masked_hint ? ` (${secret.masked_hint})` : ''}
              </option>
            ))}
          </select>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="grid gap-2">
            <Label>Trigger mode</Label>
            <select
              className={selectClassName}
              disabled={!props.canEdit || props.busy}
              value={props.triggerMode}
              onChange={(e) => props.onTriggerModeChange(e.target.value)}
            >
              <option value="reactive">Reactive</option>
              <option value="scheduled">Scheduled</option>
              <option value="manual">Manual</option>
            </select>
          </div>
          <div className="grid gap-2">
            <Label>Debounce (seconds)</Label>
            <Input
              type="number"
              disabled={!props.canEdit || props.busy}
              value={props.debounceSeconds}
              onChange={(e) => props.onDebounceSecondsChange(Number(e.target.value))}
            />
          </div>
        </div>
        <div className="grid gap-2">
          <Label>Schedule cron</Label>
          <Input
            disabled={!props.canEdit || props.busy}
            value={props.scheduleCron}
            onChange={(e) => props.onScheduleCronChange(e.target.value)}
            placeholder="0 */6 * * *"
          />
        </div>
        <div className="grid gap-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Label>Connector config (JSON)</Label>
            <div className="flex items-center gap-1.5">
              <Badge variant="outline" className="text-xs font-normal">
                v{cfg.version_num}
              </Badge>
              {isConnectorDirty ? (
                <Badge
                  variant="outline"
                  data-testid="config-dirty-badge"
                  className="border-status-pending/60 text-xs font-normal text-status-pending"
                >
                  Modified from v{cfg.version_num}
                </Badge>
              ) : null}
            </div>
          </div>
          <Textarea
            className="min-h-40 font-mono text-xs"
            disabled={!props.canEdit || props.busy}
            value={props.configJson}
            onChange={(e) => props.onConfigJsonChange(e.target.value)}
          />
        </div>
        {props.canEdit && isConnectorDirty ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" disabled={props.busy} onClick={props.onSaveVersion}>
              Save new version
            </Button>
            <Button type="button" variant="ghost" disabled={props.busy} onClick={props.onResetConfig}>
              Discard changes
            </Button>
          </div>
        ) : null}
        <VersionHistorySection
          versions={cfg.versions.map((v) => ({
            id: v.id,
            version_num: v.version_num,
            label: v.created_at || undefined,
          }))}
          activeVersionId={cfg.active_version_id}
          canEdit={props.canEdit}
          busy={props.busy}
          inspectVersionId={props.inspectVersionId}
          inspectSnapshot={props.inspectSnapshot}
          onInspect={props.onInspectVersion}
          onRevert={props.onRevertVersion}
        />
      </div>
    )
  }

  const savedModel = cfg.model || 'claude-sonnet-4-6'
  const savedPrompt = cfg.prompt || ''
  const savedAllowInternet = Boolean(cfg.allow_internet_access)
  const savedTemplateRef = cfg.template_ref ?? null
  const isPromptModified = props.prompt !== savedPrompt
  const isLlmDirty =
    isPromptModified ||
    props.model !== savedModel ||
    props.allowInternet !== savedAllowInternet ||
    (props.templateRef ?? null) !== savedTemplateRef ||
    Boolean(props.coeditDraft)

  return (
    <div className="space-y-4">
      <div className="grid gap-2">
        <Label>Model</Label>
        <select
          className={selectClassName}
          disabled={!props.canEdit || props.busy}
          value={props.model}
          onChange={(e) => props.onModelChange(e.target.value)}
        >
          {(props.models.length
            ? props.models
            : [
                { id: 'claude-sonnet-4-6', label: 'claude-sonnet-4-6' },
                { id: 'claude-opus-4-6', label: 'claude-opus-4-6' },
                { id: 'gemini-2.5-pro', label: 'gemini-2.5-pro' },
                { id: 'gpt-5.4', label: 'gpt-5.4' },
              ]
          ).map((m) => (
            <option key={m.id} value={m.id}>
              {m.label || m.id}
            </option>
          ))}
        </select>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          disabled={!props.canEdit || props.busy}
          checked={props.allowInternet}
          onChange={(e) => props.onAllowInternetChange(e.target.checked)}
        />
        Allow internet access
      </label>

      <div className="space-y-2 rounded-lg border border-border p-3">
        <Label className="text-xs text-muted-foreground">Best-practice template &amp; chat co-editor</Label>
        <select
          className={selectClassName}
          disabled={!props.canEdit || props.busy}
          value={props.templateRef || ''}
          onChange={(e) => props.onTemplateRefChange(e.target.value || null)}
        >
          <option value="">No template</option>
          {props.templates.map((tpl) => (
            <option key={tpl.slug} value={tpl.slug}>
              {tpl.name}
            </option>
          ))}
        </select>
        <Input
          disabled={!props.canEdit || props.busy}
          value={props.coeditInstruction}
          placeholder="Ask global chat agent to refine prompt or apply template…"
          onChange={(e) => props.onCoeditInstructionChange(e.target.value)}
        />
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            size="sm"
            variant="secondary"
            disabled={!props.canEdit || props.busy}
            onClick={props.onGenerateDraft}
          >
            Generate draft
          </Button>
          {props.coeditDraft ? (
            <Button type="button" size="sm" variant="ghost" onClick={props.onDiscardDraft}>
              Discard draft
            </Button>
          ) : null}
        </div>
        {props.coeditDraft ? (
          <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs">
            Draft ready — click Save New Version to mint v{nextVersion}
          </p>
        ) : null}
      </div>

      <div className="grid gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Label>Prompt</Label>
          <div className="flex items-center gap-1.5">
            <Badge variant="outline" className="text-xs font-normal">
              v{cfg.version_num}
            </Badge>
            {isLlmDirty ? (
              <Badge
                variant="outline"
                data-testid="config-dirty-badge"
                className="border-status-pending/60 text-xs font-normal text-status-pending"
              >
                {isPromptModified ? `Markdown modified from v${cfg.version_num}` : `Modified from v${cfg.version_num}`}
              </Badge>
            ) : null}
          </div>
        </div>
        <Textarea
          className={cn('min-h-48', isPromptModified && 'border-status-pending/60')}
          disabled={!props.canEdit || props.busy}
          value={props.prompt}
          onChange={(e) => props.onPromptChange(e.target.value)}
        />
      </div>

      {props.canEdit && isLlmDirty ? (
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" disabled={props.busy} onClick={props.onSaveVersion}>
            Save new version
          </Button>
          <Button type="button" variant="ghost" disabled={props.busy} onClick={props.onResetConfig}>
            Discard changes
          </Button>
        </div>
      ) : null}

      <VersionHistorySection
        versions={cfg.versions.map((v) => ({
          id: v.id,
          version_num: v.version_num,
          label: [v.model, v.template_ref, v.created_at].filter(Boolean).join(' · '),
        }))}
        activeVersionId={cfg.active_version_id}
        canEdit={props.canEdit}
        busy={props.busy}
        inspectVersionId={props.inspectVersionId}
        inspectSnapshot={props.inspectSnapshot}
        onInspect={props.onInspectVersion}
        onRevert={props.onRevertVersion}
      />
    </div>
  )
}

function ContextConfigureTab(props: {
  detail: ContextDetail
  canEdit: boolean
  busy: boolean
  markdown: string
  changeSummary: string
  inspectVersionId: string | null
  inspectSnapshot: string
  onMarkdownChange: (v: string) => void
  onChangeSummaryChange: (v: string) => void
  onResetConfig: () => void
  onExpandChild: (id: string) => void
  onSaveVersion: () => void
  onInspectVersion: (id: string) => void
  onRevertVersion: (id: string, versionNum: number) => void
}) {
  const cfg = props.detail.configure
  if (props.detail.node_kind === 'collection') {
    return (
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          {props.detail.collection_mode ? (
            <Badge variant="secondary">{COLLECTION_MODE_LABEL[props.detail.collection_mode]}</Badge>
          ) : null}
          {props.detail.schema_ref ? (
            <Badge variant="outline" className="text-xs">
              schema: {props.detail.schema_ref}
            </Badge>
          ) : null}
          <Badge variant="outline" className="text-xs">
            {cfg.children.length} items
          </Badge>
        </div>
        <div className="space-y-2">
          {cfg.children.slice(0, 12).map((child) => (
            <button
              key={child.id}
              type="button"
              className="flex w-full items-center justify-between rounded-md border border-border px-3 py-2 text-left text-sm hover:bg-muted/50"
              onClick={() => props.onExpandChild(child.id)}
            >
              <span className="font-medium">{child.title}</span>
              <ExternalLinkIcon className="size-3.5 text-muted-foreground" />
            </button>
          ))}
        </div>
      </div>
    )
  }

  const propertyEntries = Object.entries(cfg.properties || {}).filter(
    ([, value]) => value !== undefined && value !== '',
  )
  const savedMarkdown = cfg.markdown || ''
  const isMarkdownDirty = props.markdown !== savedMarkdown

  return (
    <div className="space-y-4">
      {propertyEntries.length ? (
        <div className="flex flex-wrap gap-2">
          {propertyEntries.map(([key, value]) => (
            <Badge key={key} variant="secondary" className="text-xs font-normal">
              <span className="text-muted-foreground">{key}:</span>{' '}
              <span className="font-medium">{formatPropertyValue(value)}</span>
            </Badge>
          ))}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">No structured properties.</p>
      )}
      <div className="grid gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Label>Markdown</Label>
          <div className="flex items-center gap-1.5">
            {cfg.version_num ? (
              <Badge variant="outline" className="text-xs font-normal">
                v{cfg.version_num}
              </Badge>
            ) : null}
            {isMarkdownDirty ? (
              <Badge
                variant="outline"
                data-testid="config-dirty-badge"
                className="border-status-pending/60 text-xs font-normal text-status-pending"
              >
                {cfg.version_num ? `Markdown modified from v${cfg.version_num}` : 'Unsaved changes'}
              </Badge>
            ) : null}
          </div>
        </div>
        <Textarea
          className={cn('min-h-40 font-mono text-xs', isMarkdownDirty && 'border-status-pending/60')}
          disabled={!props.canEdit || props.busy}
          value={props.markdown}
          onChange={(e) => props.onMarkdownChange(e.target.value)}
        />
      </div>
      {props.canEdit && isMarkdownDirty ? (
        <div className="space-y-2">
          <p className="text-xs text-muted-foreground">Change summary</p>
          <Input
            value={props.changeSummary}
            onChange={(e) => props.onChangeSummaryChange(e.target.value)}
            placeholder="What changed in this version?"
          />
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" disabled={props.busy} onClick={props.onSaveVersion}>
              Save new version
            </Button>
            <Button type="button" variant="ghost" disabled={props.busy} onClick={props.onResetConfig}>
              Discard changes
            </Button>
          </div>
        </div>
      ) : null}
      <VersionHistorySection
        versions={cfg.versions.map((v) => ({
          id: v.id,
          version_num: v.version_num,
          label: `${v.actor_type}:${v.actor_id} · ${v.change_summary || ''}`,
        }))}
        activeVersionId={cfg.current_version_id}
        canEdit={props.canEdit}
        busy={props.busy}
        inspectVersionId={props.inspectVersionId}
        inspectSnapshot={props.inspectSnapshot}
        onInspect={props.onInspectVersion}
        onRevert={props.onRevertVersion}
      />
    </div>
  )
}

function AgentStatusTab({
  detail,
  openFlagCount,
  onRefresh,
}: {
  detail: AgentDetail
  openFlagCount: number
  onRefresh: () => Promise<void>
}) {
  const [queuing, setQueuing] = useState(false)
  const [stopping, setStopping] = useState(false)
  const canRunNow =
    (detail.executor_kind === 'llm' ||
      detail.slug === 'agent-supervisor' ||
      detail.configure.handler_ref === 'specialist.agent_supervisor') &&
    (detail.effective_permission === 'edit' || detail.effective_permission === 'admin')
  const hasActiveRun = detail.status.runs.some(
    (run) => run.status === 'pending' || run.status === 'running',
  )

  async function handleRunNow() {
    setQueuing(true)
    try {
      const res = await fetch(`${apiBase}/v1/agents/${detail.id}/run`, { method: 'POST' })
      if (!res.ok) {
        toast.error(await parseApiError(res))
        return
      }
      toast.success('Agent run queued')
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setQueuing(false)
    }
  }

  async function handleStopRun() {
    setStopping(true)
    try {
      const res = await fetch(`${apiBase}/v1/agents/${detail.id}/stop`, { method: 'POST' })
      if (!res.ok) {
        toast.error(await parseApiError(res))
        return
      }
      toast.success('Agent run stopped')
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setStopping(false)
    }
  }

  const lastRun = detail.status.runs[0]
  return (
    <div className="space-y-4">
      {canRunNow ? (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={queuing || !detail.is_enabled}
            onClick={() => void handleRunNow()}
          >
            <PlayIcon className="mr-1.5 h-3.5 w-3.5" />
            {queuing ? 'Queuing…' : 'Run now'}
          </Button>
          {hasActiveRun ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={stopping}
              onClick={() => void handleStopRun()}
            >
              <SquareIcon className="mr-1.5 h-3.5 w-3.5" />
              {stopping ? 'Stopping…' : 'Stop'}
            </Button>
          ) : null}
        </div>
      ) : null}
      <StatusStats
        items={[
          {
            label: 'Last run',
            value: lastRun ? <StatusBadge status={lastRun.status} /> : '—',
          },
          { label: 'Open flags', value: String(openFlagCount) },
          {
            label: 'Active sessions',
            value: String(detail.status.sessions.filter((s) => s.status === 'active' || s.status === 'pending').length),
          },
        ]}
      />
      <Separator />
      <section className="space-y-2">
        <h3 className="text-sm font-medium">Recent runs</h3>
        {detail.status.runs.length ? (
          detail.status.runs.map((run) => (
            <div key={run.id} className="rounded-md border border-border p-2 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge status={run.status} />
                <span>{run.trigger_reason || 'trigger'}</span>
                {(run.attempt_count ?? 0) > 1 ? (
                  <Badge variant="outline" className="text-xs">
                    Attempt {run.attempt_count}
                  </Badge>
                ) : null}
                {run.langfuse_trace_id ? (
                  <Badge variant="outline" className="font-mono text-xs">
                    {run.langfuse_trace_id}
                  </Badge>
                ) : null}
              </div>
              {run.status_message ? (
                <p className="mt-1 text-foreground">{run.status_message}</p>
              ) : null}
              {run.error_message ? (
                <p className="mt-1 text-status-failed">{run.error_message}</p>
              ) : null}
              <p className="mt-1 text-muted-foreground">
                Nodelets {run.completed_nodelet_count}/{run.nodelet_count} · tokens{' '}
                {run.input_tokens + run.output_tokens} · ${run.cost_usd}
              </p>
            </div>
          ))
        ) : (
          <p className="text-xs text-muted-foreground">No runs yet.</p>
        )}
      </section>
      {detail.configure.handler_ref === 'specialist.tavus_sdr' ? (
        <section className="space-y-2">
          <h3 className="text-sm font-medium">Recent sessions</h3>
          {detail.status.sessions.length ? (
            detail.status.sessions.map((session) => (
              <div key={session.id} className="rounded-md border border-border p-2 text-xs">
                <p className="font-medium">
                  {session.variant_key || '—'} · {session.status}
                </p>
                <p className="text-muted-foreground">
                  {session.external_session_id || session.id}
                  {session.duration_sec != null ? ` · ${session.duration_sec}s` : ''}
                </p>
              </div>
            ))
          ) : (
            <p className="text-xs text-muted-foreground">No sessions yet.</p>
          )}
        </section>
      ) : null}
    </div>
  )
}

function ContextStatusTab({ detail }: { detail: ContextDetail }) {
  return (
    <div className="space-y-4">
      <StatusStats
        items={[
          { label: 'Versions', value: String(detail.status.version_count) },
          { label: 'Children', value: String(detail.status.child_count) },
          { label: 'Unreviewed', value: String(detail.status.unreviewed_count) },
          { label: 'Last updated', value: detail.status.last_updated_at || '—' },
        ]}
      />
      <Separator />
      <section className="space-y-2">
        <h3 className="text-sm font-medium">Recent activity</h3>
        {detail.status.recent_activity.length ? (
          detail.status.recent_activity.map((act, index) => (
            <div key={`${act.version_num}-${index}`} className="rounded-md border border-border p-2 text-xs">
              <p className="font-medium">
                v{act.version_num} by {act.actor_type}:{act.actor_id}
              </p>
              <p className="text-muted-foreground">{act.change_summary || '—'}</p>
            </div>
          ))
        ) : (
          <p className="text-xs text-muted-foreground">No commits yet.</p>
        )}
      </section>
    </div>
  )
}

function FlagsTab({
  flags,
  canEdit,
  busy,
  concern,
  onConcernChange,
  onRaise,
  onAddress,
}: {
  flags: NodeFlag[]
  canEdit: boolean
  busy: boolean
  concern: string
  onConcernChange: (v: string) => void
  onRaise: () => void
  onAddress: (id: string) => void
}) {
  const sorted = [...flags].sort((a, b) => Number(a.addressed) - Number(b.addressed))
  return (
    <div className="space-y-4">
      {canEdit ? (
        <p className="text-sm font-medium">Raise red flag</p>
      ) : null}
      {canEdit ? (
        <div className="space-y-2">
          <Textarea
            value={concern}
            onChange={(e) => onConcernChange(e.target.value)}
            placeholder="Describe the concern…"
            className="min-h-20"
          />
          <Button type="button" disabled={busy || !concern.trim()} onClick={onRaise}>
            Raise red flag
          </Button>
        </div>
      ) : null}
      <Separator />
      {sorted.length ? (
        sorted.map((flag) => (
          <div key={flag.id} className="space-y-2 rounded-md border border-border p-3">
            <div className="flex items-start justify-between gap-2">
              <p className="text-sm">{flag.concern}</p>
              <Badge variant={flag.addressed ? 'secondary' : 'destructive'} className="text-xs">
                {flag.addressed ? 'Addressed' : 'Open'}
              </Badge>
            </div>
            <p className="text-xs text-muted-foreground">
              {flag.author_type}:{flag.author_id}
              {flag.suggested_template_ref ? ` · suggests ${flag.suggested_template_ref}` : ''}
            </p>
            {flag.addressed ? (
              <p className="text-xs text-muted-foreground">
                Addressed by {flag.addressed_by || '—'}
                {flag.addressed_at ? ` · ${flag.addressed_at}` : ''}
              </p>
            ) : canEdit ? (
              <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => onAddress(flag.id)}>
                Mark addressed
              </Button>
            ) : null}
          </div>
        ))
      ) : (
        <p className="text-xs text-muted-foreground">No flags on this node.</p>
      )}
    </div>
  )
}

function AccessTab({
  department,
  effectivePermission,
  rules,
  accessDraft,
  canAdmin,
  busy,
  onDraftChange,
  onSave,
}: {
  department: string
  effectivePermission: EffectivePermission
  rules: AccessRule[]
  accessDraft: Record<string, EffectivePermission | ''>
  canAdmin: boolean
  busy: boolean
  onDraftChange: (groupId: string, value: EffectivePermission | '') => void
  onSave: () => void
}) {
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm text-muted-foreground">Your permission</span>
        <PermissionBadge level={effectivePermission} />
        <Badge variant="outline" className="text-xs">
          {departmentLabel(department)} swimlane
        </Badge>
      </div>
      <div className="space-y-2">
        {rules.map((rule) => (
          <div key={rule.group_id} className="rounded-md border border-border p-3 text-xs">
            <p className="text-sm font-medium">{rule.group_name}</p>
            <p className="mt-1 text-muted-foreground">
              Swimlane {PERMISSION_LABEL[rule.swimlane_permission]}
              {rule.node_permission
                ? ` · override ${PERMISSION_LABEL[rule.node_permission]}`
                : ' · inherit swimlane'}
              {' · effective '}
              {PERMISSION_LABEL[rule.effective_permission]}
            </p>
            {canAdmin ? (
              <select
                className={cn(selectClassName, 'mt-2')}
                disabled={busy}
                value={accessDraft[rule.group_id] ?? ''}
                onChange={(e) =>
                  onDraftChange(rule.group_id, (e.target.value || '') as EffectivePermission | '')
                }
              >
                <option value="">Inherit swimlane</option>
                <option value="minimum">Minimum</option>
                <option value="view">View</option>
                <option value="edit">Edit</option>
                <option value="admin">Admin</option>
              </select>
            ) : null}
          </div>
        ))}
      </div>
      {canAdmin ? (
        <Button type="button" disabled={busy} onClick={onSave}>
          Save access overrides
        </Button>
      ) : null}
    </div>
  )
}

function ReadOnlyNotice({ title, body }: { title: string; body: string }) {
  return (
    <div className="rounded-lg border border-border bg-muted/30 p-4">
      <p className="text-sm font-medium">{title}</p>
      <p className="mt-1 text-sm text-muted-foreground">{body}</p>
    </div>
  )
}

function StatusStats({ items }: { items: Array<{ label: string; value: ReactNode }> }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {items.map((item) => (
        <div key={item.label} className="rounded-md border border-border p-3">
          <p className="text-xs text-muted-foreground">{item.label}</p>
          <div className="mt-1 text-sm font-medium">{item.value}</div>
        </div>
      ))}
    </div>
  )
}