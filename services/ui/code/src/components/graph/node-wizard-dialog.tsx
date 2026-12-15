import { useCallback, useEffect, useMemo, useState } from 'react'
import { ArrowLeftIcon } from 'lucide-react'
import { toast } from 'sonner'

import type { SelectedGraphNode } from '@/components/graph/node-drawer'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import {
  CONNECTOR_CATALOG,
  CONNECTOR_PROVIDERS,
  getConnectorProvider,
  isSpecialistConnector,
  type ConnectorDirection,
  type ConnectorProviderId,
} from '@/lib/connector-catalog'
import {
  DEPARTMENT_LABEL,
  DEPARTMENT_ORDER,
  NODE_KIND_CLASS,
  NODE_KIND_LABEL,
  type CollectionMode,
  type NodeKind,
} from '@/lib/graph-types'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'
const GRID = 20
const PAIR_OFFSET_X = 280
const DEFAULT_MODEL = 'claude-sonnet-4-6'
const TAVUS_DEFAULT_FACE = 'r3eedfad2a2f'

const selectClassName =
  'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50'

export type ExistingGraphNode = {
  id: string
  nodeType: 'agent' | 'context'
  kind: NodeKind
  title: string
  slug?: string
  path?: string
  department?: string
  connectorType?: string
  hasWriter?: boolean
}

function canAcceptNewWriter(node: ExistingGraphNode | undefined): boolean {
  if (!node || node.nodeType !== 'context') return false
  if (node.kind === 'guidance') return false
  if (node.kind === 'document' && node.hasWriter) return false
  return true
}

export type NodeWizardDialogProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCreated: (selected: SelectedGraphNode) => Promise<void> | void
  initialPosition?: { x: number; y: number } | null
  initialDepartment?: string
  existingNodes: ExistingGraphNode[]
}

type NodeTemplate = {
  slug: string
  name: string
  description: string | null
  target_type: 'agent' | 'context'
  executor_kind: string | null
  context_node_kind: string | null
  target_connector_type: string | null
  direction: string | null
  handler_ref: string | null
  default_model: string | null
  default_prompt: string | null
  default_allow_internet_access: boolean
  default_config: Record<string, unknown>
  default_collection_mode: string | null
  default_markdown: string | null
  recommended_input_paths: string[]
  recommended_output_paths: string[]
}

type ModelOption = { id: string; label?: string }
type SecretItem = { id: string; name: string; connector_type: string }

type WizardPath =
  | 'basic-agent'
  | 'specialist-agent'
  | 'context'
  | 'connector'

type ContextKind = 'guidance' | 'document' | 'collection'

/** Matches POST /v1/agents wiring in aiorg/nodes.py _validate_and_write_agent_wiring */
type AgentInputWire = {
  source_context_id: string
  read_mode?: 'full_doc' | 'retrieval'
  slot_name?: string
  triggers_run?: boolean
}

type AgentOutputWire =
  | { target_context_id: string; slot_name?: string }
  | { target_agent_id: string; slot_name?: string }

async function parseApiError(res: Response): Promise<string> {
  const data = (await res.json()) as { detail?: string }
  return data.detail || `HTTP ${res.status}`
}

function snapGrid(value: number): number {
  return Math.round(value / GRID) * GRID
}

function defaultDepartment(initial?: string): string {
  const key = (initial || 'engineering').trim().toLowerCase()
  if ((DEPARTMENT_ORDER as readonly string[]).includes(key)) return key
  return 'engineering'
}

function contextNodeByPath(
  nodes: ExistingGraphNode[],
  path: string,
): ExistingGraphNode | undefined {
  return nodes.find((n) => n.nodeType === 'context' && n.path === path)
}

function partitionRecommendedPaths(
  paths: string[],
  existingNodes: ExistingGraphNode[],
): { matchedIds: string[]; missingPaths: string[] } {
  const matchedIds: string[] = []
  const missingPaths: string[] = []
  for (const path of paths) {
    const node = contextNodeByPath(existingNodes, path)
    if (node) matchedIds.push(node.id)
    else missingPaths.push(path)
  }
  return { matchedIds, missingPaths }
}

function OptionCard({
  title,
  description,
  kind,
  onClick,
}: {
  title: string
  description: string
  kind?: NodeKind
  onClick: () => void
}) {
  const accent = kind ? NODE_KIND_CLASS[kind] : null
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        'flex w-full flex-col gap-1 rounded-xl border border-border bg-card p-4 text-left shadow-sm transition-colors hover:bg-accent',
        accent && accent.border,
      )}
    >
      <span className={cn('text-sm font-medium', accent?.text)}>{title}</span>
      <span className="text-sm text-muted-foreground">{description}</span>
    </button>
  )
}

function TemplatePickGrid({
  templates,
  onPick,
  onBlank,
  blankTitle = 'Blank',
  blankLabel,
}: {
  templates: NodeTemplate[]
  onPick: (tpl: NodeTemplate) => void
  onBlank: () => void
  blankTitle?: string
  blankLabel: string
}) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {templates.map((tpl) => (
        <button
          key={tpl.slug}
          type="button"
          onClick={() => onPick(tpl)}
          className="flex flex-col gap-1 rounded-xl border border-border bg-card p-4 text-left shadow-sm transition-colors hover:bg-accent"
        >
          <span className="text-sm font-medium">{tpl.name}</span>
          {tpl.description ? (
            <span className="text-sm text-muted-foreground">{tpl.description}</span>
          ) : null}
        </button>
      ))}
      <button
        type="button"
        onClick={onBlank}
        className="flex flex-col gap-1 rounded-xl border border-dashed border-border bg-transparent p-4 text-left text-muted-foreground transition-colors hover:bg-accent/50 hover:text-foreground"
      >
        <span className="text-sm font-medium">{blankTitle}</span>
        <span className="text-xs text-muted-foreground">{blankLabel}</span>
      </button>
    </div>
  )
}

function MissingPathNotes({ paths }: { paths: string[] }) {
  if (!paths.length) return null
  return (
    <ul className="space-y-1 text-xs text-muted-foreground">
      {paths.map((path) => (
        <li key={path}>
          Recommended context <span className="font-medium text-foreground">{path}</span> isn&apos;t on
          the map yet — you can wire it in the drawer.
        </li>
      ))}
    </ul>
  )
}

function UnboundSecretBanner() {
  return (
    <div
      role="alert"
      className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive"
    >
      No connection secret selected. This connector will be created Off and cannot be enabled until a
      secret is bound.
    </div>
  )
}

export function NodeWizardDialog({
  open,
  onOpenChange,
  onCreated,
  initialPosition,
  initialDepartment,
  existingNodes,
}: NodeWizardDialogProps) {
  const [path, setPath] = useState<WizardPath | null>(null)
  const [step, setStep] = useState(1)
  const [contextKind, setContextKind] = useState<ContextKind>('document')
  const [submitting, setSubmitting] = useState(false)

  const [templates, setTemplates] = useState<NodeTemplate[]>([])
  const [models, setModels] = useState<ModelOption[]>([])
  const [secrets, setSecrets] = useState<SecretItem[]>([])
  const [catalogLoading, setCatalogLoading] = useState(false)

  const [selectedTemplate, setSelectedTemplate] = useState<NodeTemplate | null>(null)
  const [missingRecommendedPaths, setMissingRecommendedPaths] = useState<string[]>([])

  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [department, setDepartment] = useState(() => defaultDepartment(initialDepartment))
  const [model, setModel] = useState(DEFAULT_MODEL)
  const [allowInternet, setAllowInternet] = useState(false)
  const [prompt, setPrompt] = useState('')
  const [inputContextIds, setInputContextIds] = useState<string[]>([])
  const [outputContextId, setOutputContextId] = useState('')

  const [maxDurationSec, setMaxDurationSec] = useState(900)
  const [greeting, setGreeting] = useState('Hi! How can I help you today?')
  const [knowledgeContextId, setKnowledgeContextId] = useState('')
  const [transcriptCollectionId, setTranscriptCollectionId] = useState('')

  const [collectionMode, setCollectionMode] = useState<CollectionMode>('append_only')
  const [markdown, setMarkdown] = useState('')

  const [connectorSearch, setConnectorSearch] = useState('')
  const [connectorProviderId, setConnectorProviderId] = useState<ConnectorProviderId | null>(null)
  const [connectorDirection, setConnectorDirection] = useState<ConnectorDirection | null>(null)
  const [connectorAgentTemplate, setConnectorAgentTemplate] = useState<NodeTemplate | null>(null)
  const [connectorBlankAgent, setConnectorBlankAgent] = useState(false)
  const [connectorName, setConnectorName] = useState('')
  const [secretId, setSecretId] = useState('')
  const [bespokeValues, setBespokeValues] = useState<Record<string, string>>({})
  const [pairedAgentName, setPairedAgentName] = useState('')
  const [pairedPrompt, setPairedPrompt] = useState('')
  const [connectorTargetContextId, setConnectorTargetContextId] = useState('')
  const [connectorSourceContextId, setConnectorSourceContextId] = useState('')

  const totalSteps = path === 'connector' ? 4 : path ? 3 : 1

  const contextNodes = useMemo(
    () => existingNodes.filter((n) => n.nodeType === 'context'),
    [existingNodes],
  )

  const outputEligibleContexts = useMemo(
    () => contextNodes.filter((n) => canAcceptNewWriter(n)),
    [contextNodes],
  )

  const knowledgeContexts = useMemo(
    () => contextNodes.filter((n) => n.kind === 'document' || n.kind === 'guidance'),
    [contextNodes],
  )

  const collectionContexts = useMemo(
    () => contextNodes.filter((n) => n.kind === 'collection'),
    [contextNodes],
  )

  const projectProviderIds = useMemo(() => {
    const ids = new Set<ConnectorProviderId>()
    for (const node of existingNodes) {
      if (node.kind === 'connector' && node.connectorType) {
        const t = node.connectorType as ConnectorProviderId
        if ((CONNECTOR_PROVIDERS as readonly string[]).includes(t)) ids.add(t)
      }
    }
    return ids
  }, [existingNodes])

  const basicAgentTemplates = useMemo(
    () =>
      templates.filter(
        (t) =>
          t.target_type === 'agent' &&
          t.executor_kind === 'llm' &&
          !t.direction &&
          !t.target_connector_type,
      ),
    [templates],
  )

  const specialistPresets = useMemo(
    () =>
      templates.filter(
        (t) =>
          t.target_type === 'agent' &&
          t.executor_kind === 'specialist' &&
          t.handler_ref === 'specialist.tavus_sdr',
      ),
    [templates],
  )

  const contextTemplatesForKind = useMemo(
    () =>
      templates.filter(
        (t) => t.target_type === 'context' && t.context_node_kind === contextKind,
      ),
    [templates, contextKind],
  )

  const connectorProvider = connectorProviderId
    ? getConnectorProvider(connectorProviderId)
    : undefined

  const connectorMcpAgentTemplates = useMemo(() => {
    if (!connectorProviderId || !connectorDirection) return []
    return templates.filter(
      (t) =>
        t.target_type === 'agent' &&
        t.executor_kind === 'llm' &&
        t.target_connector_type === connectorProviderId &&
        t.direction === connectorDirection,
    )
  }, [templates, connectorProviderId, connectorDirection])

  const specialistConnectorMode =
    connectorProviderId &&
    connectorDirection &&
    isSpecialistConnector(connectorProviderId, connectorDirection)

  const filteredConnectorProviders = useMemo(() => {
    const q = connectorSearch.trim().toLowerCase()
    return CONNECTOR_CATALOG.filter((spec) => {
      if (!q) return true
      return (
        spec.label.toLowerCase().includes(q) ||
        spec.description.toLowerCase().includes(q) ||
        spec.id.includes(q)
      )
    })
  }, [connectorSearch])

  const inProjectProviders = useMemo(() => {
    const list = filteredConnectorProviders.filter((s) => projectProviderIds.has(s.id))
    if (projectProviderIds.size === 0) return filteredConnectorProviders
    return list.length ? list : filteredConnectorProviders
  }, [filteredConnectorProviders, projectProviderIds])

  const otherProviders = useMemo(() => {
    if (projectProviderIds.size === 0) return []
    return filteredConnectorProviders.filter((s) => !projectProviderIds.has(s.id))
  }, [filteredConnectorProviders, projectProviderIds])

  const resetWizard = useCallback(() => {
    setPath(null)
    setStep(1)
    setContextKind('document')
    setSubmitting(false)
    setSelectedTemplate(null)
    setMissingRecommendedPaths([])
    setName('')
    setDescription('')
    setDepartment(defaultDepartment(initialDepartment))
    setModel(DEFAULT_MODEL)
    setAllowInternet(false)
    setPrompt('')
    setInputContextIds([])
    setOutputContextId('')
    setMaxDurationSec(900)
    setGreeting('Hi! How can I help you today?')
    setKnowledgeContextId('')
    setTranscriptCollectionId('')
    setCollectionMode('append_only')
    setMarkdown('')
    setConnectorSearch('')
    setConnectorProviderId(null)
    setConnectorDirection(null)
    setConnectorAgentTemplate(null)
    setConnectorBlankAgent(false)
    setConnectorName('')
    setSecretId('')
    setBespokeValues({})
    setPairedAgentName('')
    setPairedPrompt('')
    setConnectorTargetContextId('')
    setConnectorSourceContextId('')
  }, [initialDepartment])

  useEffect(() => {
    if (open) resetWizard()
  }, [open, resetWizard])

  useEffect(() => {
    if (!open) return
    let cancelled = false
    setCatalogLoading(true)
    void (async () => {
      try {
        const [tplRes, modelRes] = await Promise.all([
          fetch(`${apiBase}/v1/templates`),
          fetch(`${apiBase}/v1/models`),
        ])
        if (cancelled) return
        if (tplRes.ok) {
          const data = (await tplRes.json()) as { templates?: NodeTemplate[] }
          setTemplates(data.templates ?? [])
        }
        if (modelRes.ok) {
          const data = (await modelRes.json()) as { models?: ModelOption[] }
          setModels(data.models ?? [])
        }
      } catch {
        // Wizard still works with blank flows.
      } finally {
        if (!cancelled) setCatalogLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [open])

  useEffect(() => {
    if (!open || path !== 'connector' || step !== 4 || !connectorProviderId) return
    let cancelled = false
    void (async () => {
      try {
        const res = await fetch(
          `${apiBase}/v1/secrets?connector_type=${encodeURIComponent(connectorProviderId)}`,
        )
        if (!res.ok || cancelled) return
        const data = (await res.json()) as { secrets?: SecretItem[] }
        setSecrets(data.secrets ?? [])
      } catch {
        if (!cancelled) setSecrets([])
      }
    })()
    return () => {
      cancelled = true
    }
  }, [open, path, step, connectorProviderId])

  const applyBasicTemplate = useCallback(
    (tpl: NodeTemplate | null) => {
      setSelectedTemplate(tpl)
      if (!tpl) {
        setModel(DEFAULT_MODEL)
        setAllowInternet(false)
        setPrompt('')
        setInputContextIds([])
        setOutputContextId('')
        setMissingRecommendedPaths([])
        return
      }
      setModel(tpl.default_model || DEFAULT_MODEL)
      setAllowInternet(Boolean(tpl.default_allow_internet_access))
      setPrompt(tpl.default_prompt || '')
      const inputs = partitionRecommendedPaths(tpl.recommended_input_paths, existingNodes)
      const outputs = partitionRecommendedPaths(tpl.recommended_output_paths, existingNodes)
      const outId = outputs.matchedIds.find((id) => {
        const node = existingNodes.find((n) => n.id === id)
        return canAcceptNewWriter(node)
      })
      setInputContextIds(inputs.matchedIds)
      setOutputContextId(outId || '')
      setMissingRecommendedPaths([...inputs.missingPaths, ...outputs.missingPaths])
    },
    [existingNodes],
  )

  const applyContextTemplate = useCallback((tpl: NodeTemplate | null) => {
    setSelectedTemplate(tpl)
    if (!tpl) {
      setCollectionMode('append_only')
      setMarkdown('')
      return
    }
    if (tpl.default_collection_mode === 'keyed' || tpl.default_collection_mode === 'append_only') {
      setCollectionMode(tpl.default_collection_mode)
    }
    setMarkdown(tpl.default_markdown || '')
  }, [])

  const applyTavusPreset = useCallback(
    (tpl: NodeTemplate | null) => {
      setSelectedTemplate(tpl)
      if (!tpl) {
        setName('')
        setDescription('')
        setPrompt('')
        setGreeting('Hi! How can I help you today?')
        setMaxDurationSec(900)
        setKnowledgeContextId('')
        setTranscriptCollectionId('')
        setMissingRecommendedPaths([])
        return
      }
      setName(tpl.name.replace(/ \(Tavus\)$/i, ''))
      setDescription(tpl.description || '')
      setPrompt(tpl.default_prompt || '')
      const cfg = tpl.default_config || {}
      if (typeof cfg.max_duration_sec === 'number') setMaxDurationSec(cfg.max_duration_sec)
      const variants = cfg.variants as Record<string, { greeting?: string }> | undefined
      const firstVariant = variants ? Object.values(variants)[0] : undefined
      if (firstVariant?.greeting) setGreeting(firstVariant.greeting)
      const inputs = partitionRecommendedPaths(tpl.recommended_input_paths, existingNodes)
      const outputs = partitionRecommendedPaths(tpl.recommended_output_paths, existingNodes)
      setKnowledgeContextId(inputs.matchedIds[0] || '')
      setTranscriptCollectionId(outputs.matchedIds[0] || '')
      setMissingRecommendedPaths([...inputs.missingPaths, ...outputs.missingPaths])
    },
    [existingNodes],
  )

  const prepareConnectorStep4 = useCallback(
    (tpl: NodeTemplate | null, blankAgent: boolean) => {
      const provider = connectorProviderId ? getConnectorProvider(connectorProviderId) : undefined
      const direction = connectorDirection
      if (!provider || !direction) return

      const specialist = isSpecialistConnector(provider.id, direction)
      const defaultConnectorName = specialist
        ? `${provider.label} Pull`
        : `${provider.label} ${direction === 'pull' ? 'Pull' : 'Push'}`
      setConnectorName(defaultConnectorName)
      const initialDept = initialDepartment?.trim().toLowerCase()
      setDepartment(
        initialDept && (DEPARTMENT_ORDER as readonly string[]).includes(initialDept)
          ? initialDept
          : defaultDepartment(provider.defaultDepartment),
      )

      const fields = provider.fieldsByDirection[direction] ?? []
      const nextBespoke: Record<string, string> = {}
      for (const field of fields) {
        nextBespoke[field.key] =
          bespokeValues[field.key] ??
          (field.defaultValue !== undefined ? String(field.defaultValue) : '')
      }
      setBespokeValues(nextBespoke)

      if (specialist) {
        const specialistTpl =
          tpl ||
          templates.find(
            (t) =>
              t.slug === `connector-${provider.id}-pull` ||
              (t.target_connector_type === provider.id &&
                t.direction === 'pull' &&
                t.executor_kind === 'python_connector'),
          ) ||
          null
        setSelectedTemplate(specialistTpl)
        const outputs = partitionRecommendedPaths(
          specialistTpl?.recommended_output_paths ?? [],
          existingNodes,
        )
        const outId = outputs.matchedIds.find((id) => {
          const node = existingNodes.find((n) => n.id === id)
          return canAcceptNewWriter(node)
        })
        setConnectorTargetContextId(outId || '')
        setMissingRecommendedPaths(outputs.missingPaths)
        return
      }

      setConnectorAgentTemplate(tpl)
      setConnectorBlankAgent(blankAgent)
      const agentTpl = blankAgent ? null : tpl
      setPairedAgentName(
        agentTpl?.name ||
          `${provider.label} ${direction === 'pull' ? 'Pull' : 'Push'}`,
      )
      setPairedPrompt(agentTpl?.default_prompt || `You are the ${provider.label} ${direction} agent.`)
      if (direction === 'pull') {
        const outputs = partitionRecommendedPaths(
          agentTpl?.recommended_output_paths ?? [],
          existingNodes,
        )
        const outId = outputs.matchedIds.find((id) => {
          const node = existingNodes.find((n) => n.id === id)
          return canAcceptNewWriter(node)
        })
        setConnectorTargetContextId(outId || '')
        setConnectorSourceContextId('')
        setMissingRecommendedPaths(outputs.missingPaths)
      } else {
        const inputs = partitionRecommendedPaths(
          agentTpl?.recommended_input_paths ?? [],
          existingNodes,
        )
        setConnectorSourceContextId(inputs.matchedIds[0] || '')
        setConnectorTargetContextId('')
        setMissingRecommendedPaths(inputs.missingPaths)
      }
    },
    [
      bespokeValues,
      connectorDirection,
      connectorProviderId,
      existingNodes,
      initialDepartment,
      templates,
    ],
  )

  const basePosition = useMemo(() => {
    const x = snapGrid(initialPosition?.x ?? 120)
    const y = snapGrid(initialPosition?.y ?? 120)
    return { x, y }
  }, [initialPosition])

  const goBack = useCallback(() => {
    if (step <= 2 || !path) {
      setPath(null)
      setStep(1)
      return
    }
    setStep((s) => s - 1)
  }, [path, step])

  const toggleInputContext = (id: string) => {
    setInputContextIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    )
  }

  async function postAgent(body: Record<string, unknown>) {
    const res = await fetch(`${apiBase}/v1/agents`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (!res.ok) throw new Error(await parseApiError(res))
    return (await res.json()) as {
      id: string
      name: string
      slug: string
      kind: NodeKind
    }
  }

  async function deleteAgent(id: string) {
    await fetch(`${apiBase}/v1/agents/${id}`, { method: 'DELETE' })
  }

  const createBasicAgent = async () => {
    const trimmed = name.trim()
    if (!trimmed) {
      toast.error('Name is required.')
      return
    }
    const inputs: AgentInputWire[] = inputContextIds.map((id) => ({
      source_context_id: id,
      read_mode: 'full_doc',
      triggers_run: true,
    }))
    const outputs: AgentOutputWire[] = outputContextId
      ? [{ target_context_id: outputContextId }]
      : []
    const body: Record<string, unknown> = {
      name: trimmed,
      description: description.trim(),
      department,
      executor_kind: 'llm',
      model,
      allow_internet_access: allowInternet,
      prompt: prompt.trim() || `You are ${trimmed}.`,
      inputs,
      outputs,
      x: basePosition.x,
      y: basePosition.y,
    }
    if (selectedTemplate?.slug) body.template_ref = selectedTemplate.slug

    setSubmitting(true)
    try {
      const created = await postAgent(body)
      onOpenChange(false)
      await onCreated({
        id: created.id,
        nodeType: 'agent',
        kind: 'agent-llm',
        title: created.name,
        slug: created.slug,
      })
      toast.success(`Created agent “${created.name}”.`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not create agent')
    } finally {
      setSubmitting(false)
    }
  }

  const createSpecialistAgent = async () => {
    const trimmed = name.trim()
    if (!trimmed) {
      toast.error('Name is required.')
      return
    }
    const inputs: AgentInputWire[] = knowledgeContextId
      ? [{ source_context_id: knowledgeContextId, read_mode: 'full_doc', slot_name: 'knowledge' }]
      : []
    const outputs: AgentOutputWire[] = transcriptCollectionId
      ? [{ target_context_id: transcriptCollectionId, slot_name: 'transcript' }]
      : []
    const variantPrompt = prompt.trim() || `You are ${trimmed}.`
    const body: Record<string, unknown> = {
      name: trimmed,
      description: description.trim(),
      department,
      executor_kind: 'specialist',
      handler_ref: 'specialist.tavus_sdr',
      prompt: variantPrompt,
      config: {
        max_duration_sec: maxDurationSec,
        variants: {
          A: {
            label: 'Default',
            weight: 100,
            greeting: greeting.trim(),
            prompt: variantPrompt,
            replica_id: TAVUS_DEFAULT_FACE,
            tts_speed: 1.0,
          },
        },
      },
      inputs,
      outputs,
      x: basePosition.x,
      y: basePosition.y,
    }
    if (selectedTemplate?.slug) body.template_ref = selectedTemplate.slug

    setSubmitting(true)
    try {
      const created = await postAgent(body)
      onOpenChange(false)
      await onCreated({
        id: created.id,
        nodeType: 'agent',
        kind: 'agent-specialist',
        title: created.name,
        slug: created.slug,
      })
      toast.success(`Created specialist “${created.name}”.`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not create specialist')
    } finally {
      setSubmitting(false)
    }
  }

  const createContextNode = async () => {
    const title = name.trim()
    if (!title) {
      toast.error('Title is required.')
      return
    }
    const body: Record<string, unknown> = {
      title,
      description: description.trim(),
      department,
      node_kind: contextKind,
      x: basePosition.x,
      y: basePosition.y,
    }
    if (contextKind === 'collection') body.collection_mode = collectionMode
    if (contextKind === 'document' || contextKind === 'guidance') {
      body.markdown = markdown.trim() || `# ${title}\n`
    }
    if (selectedTemplate?.slug) body.template_ref = selectedTemplate.slug

    setSubmitting(true)
    try {
      const res = await fetch(`${apiBase}/v1/contexts`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      const created = (await res.json()) as { id: string; title: string }
      onOpenChange(false)
      await onCreated({
        id: created.id,
        nodeType: 'context',
        kind: contextKind,
        title: created.title,
      })
      toast.success(`Created context “${created.title}”.`)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not create context')
    } finally {
      setSubmitting(false)
    }
  }

  const buildConnectorConfig = (): Record<string, unknown> => {
    const provider = connectorProviderId!
    const direction = connectorDirection!
    const spec = getConnectorProvider(provider)
    const config: Record<string, unknown> = {
      connector_type: provider,
      direction,
    }
    for (const field of spec?.fieldsByDirection[direction] ?? []) {
      const raw = bespokeValues[field.key]
      if (raw === undefined || raw === '') continue
      if (field.type === 'number') config[field.key] = Number(raw)
      else config[field.key] = raw
    }
    return config
  }

  const createConnectorFlow = async () => {
    if (!connectorProviderId || !connectorDirection) return
    const provider = getConnectorProvider(connectorProviderId)
    if (!provider) return

    const trimmedConnectorName = connectorName.trim()
    if (!trimmedConnectorName) {
      toast.error('Connector name is required.')
      return
    }

    const boundSecret = secretId.trim() || null
    const config = buildConnectorConfig()
    const specialist = isSpecialistConnector(connectorProviderId, connectorDirection)

    setSubmitting(true)
    try {
      if (specialist) {
        const outputs: AgentOutputWire[] = connectorTargetContextId
          ? [{ target_context_id: connectorTargetContextId, slot_name: 'target_context' }]
          : []
        const body: Record<string, unknown> = {
          name: trimmedConnectorName,
          description: description.trim(),
          department,
          executor_kind: 'python_connector',
          connector_type: connectorProviderId,
          handler_ref: `connector.${connectorProviderId}`,
          connection_id: boundSecret,
          is_enabled: Boolean(boundSecret),
          config,
          outputs,
          x: basePosition.x,
          y: basePosition.y,
        }
        if (selectedTemplate?.slug) body.template_ref = selectedTemplate.slug
        const created = await postAgent(body)
        onOpenChange(false)
        await onCreated({
          id: created.id,
          nodeType: 'agent',
          kind: 'connector',
          title: created.name,
          slug: created.slug,
        })
        toast.success(`Created connector “${created.name}”.`)
        return
      }

      const trimmedPairedName = pairedAgentName.trim()
      if (!trimmedPairedName) {
        toast.error('Paired agent name is required.')
        return
      }

      const connectorX =
        connectorDirection === 'pull' ? basePosition.x : basePosition.x + PAIR_OFFSET_X
      const agentX =
        connectorDirection === 'pull' ? basePosition.x + PAIR_OFFSET_X : basePosition.x
      const y = basePosition.y

      if (connectorDirection === 'pull') {
        const agentOutputs: AgentOutputWire[] = connectorTargetContextId
          ? [{ target_context_id: connectorTargetContextId, slot_name: 'target_context' }]
          : []
        const agentBody: Record<string, unknown> = {
          name: trimmedPairedName,
          description: description.trim(),
          department,
          executor_kind: 'llm',
          model: DEFAULT_MODEL,
          prompt: pairedPrompt.trim() || `You are ${trimmedPairedName}.`,
          inputs: [],
          outputs: agentOutputs,
          x: agentX,
          y,
        }
        if (connectorAgentTemplate?.slug && !connectorBlankAgent) {
          agentBody.template_ref = connectorAgentTemplate.slug
        }

        const paired = await postAgent(agentBody)
        try {
          const connectorBody: Record<string, unknown> = {
            name: trimmedConnectorName,
            description: description.trim(),
            department,
            executor_kind: 'python_connector',
            connector_type: connectorProviderId,
            handler_ref: `connector.${connectorProviderId}`,
            connection_id: boundSecret,
            is_enabled: Boolean(boundSecret),
            config,
            outputs: [
              {
                target_agent_id: paired.id,
                slot_name: `${connectorProviderId}_agent`,
              },
            ],
            x: connectorX,
            y,
          }
          const connector = await postAgent(connectorBody)
          onOpenChange(false)
          await onCreated(
            boundSecret
              ? {
                  id: paired.id,
                  nodeType: 'agent',
                  kind: 'agent-llm',
                  title: paired.name,
                  slug: paired.slug,
                }
              : {
                  id: connector.id,
                  nodeType: 'agent',
                  kind: 'connector',
                  title: connector.name,
                  slug: connector.slug,
                },
          )
          toast.success(`Created ${provider.label} pull pair.`)
        } catch (err) {
          await deleteAgent(paired.id)
          throw err
        }
        return
      }

      const connectorBody: Record<string, unknown> = {
        name: trimmedConnectorName,
        description: description.trim(),
        department,
        executor_kind: 'python_connector',
        connector_type: connectorProviderId,
        handler_ref: `connector.${connectorProviderId}`,
        connection_id: boundSecret,
        is_enabled: Boolean(boundSecret),
        config,
        x: connectorX,
        y,
      }
      const connector = await postAgent(connectorBody)
      try {
        const inputs: AgentInputWire[] = connectorSourceContextId
          ? [
              {
                source_context_id: connectorSourceContextId,
                read_mode: 'full_doc',
                slot_name: 'source_context',
                triggers_run: true,
              },
            ]
          : []
        const agentBody: Record<string, unknown> = {
          name: trimmedPairedName,
          description: description.trim(),
          department,
          executor_kind: 'llm',
          model: DEFAULT_MODEL,
          prompt: pairedPrompt.trim() || `You are ${trimmedPairedName}.`,
          inputs,
          outputs: [{ target_agent_id: connector.id, slot_name: `${connectorProviderId}_connector` }],
          x: agentX,
          y,
        }
        if (connectorAgentTemplate?.slug && !connectorBlankAgent) {
          agentBody.template_ref = connectorAgentTemplate.slug
        }
        const paired = await postAgent(agentBody)
        onOpenChange(false)
        await onCreated(
          boundSecret
            ? {
                id: paired.id,
                nodeType: 'agent',
                kind: 'agent-llm',
                title: paired.name,
                slug: paired.slug,
              }
            : {
                id: connector.id,
                nodeType: 'agent',
                kind: 'connector',
                title: connector.name,
                slug: connector.slug,
              },
        )
        toast.success(`Created ${provider.label} push pair.`)
      } catch (err) {
        await deleteAgent(connector.id)
        throw err
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Could not create connector')
    } finally {
      setSubmitting(false)
    }
  }

  const handleCreate = () => {
    if (path === 'basic-agent') void createBasicAgent()
    else if (path === 'specialist-agent') void createSpecialistAgent()
    else if (path === 'context') void createContextNode()
    else if (path === 'connector') void createConnectorFlow()
  }

  const stepLabel =
    path === null ? 'Step 1' : `Step ${step} of ${totalSteps}`

  const modelOptions =
    models.length > 0
      ? models
      : [
          { id: DEFAULT_MODEL, label: DEFAULT_MODEL },
          { id: 'claude-opus-4-6', label: 'claude-opus-4-6' },
        ]

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-screen overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <div className="flex flex-wrap items-center gap-2 pr-6">
            {path && step > 1 ? (
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                className="-ml-2"
                onClick={goBack}
              >
                <ArrowLeftIcon className="size-4" />
                <span className="sr-only">Back</span>
              </Button>
            ) : null}
            <DialogTitle>New node</DialogTitle>
            <Badge variant="secondary" className="text-xs font-normal">
              {stepLabel}
            </Badge>
          </div>
          <DialogDescription>
            {path === null
              ? 'Choose what you are adding to the org graph.'
              : catalogLoading
                ? 'Loading templates and models…'
                : 'Fill in the essentials — fine-tune wiring and prompts in the drawer after creation.'}
          </DialogDescription>
        </DialogHeader>

        {path === null && step === 1 ? (
          <div className="space-y-6">
            <section className="space-y-3">
              <h3 className="text-sm font-semibold text-foreground">Agent</h3>
              <div className="grid gap-3 sm:grid-cols-2">
                <OptionCard
                  title="Basic Agent"
                  description="LLM agent — start from a template or blank."
                  kind="agent-llm"
                  onClick={() => {
                    setPath('basic-agent')
                    setStep(2)
                  }}
                />
                <OptionCard
                  title="Specialist Agent"
                  description="Platform-authored interactive runtime (e.g. Tavus Conversation)."
                  kind="agent-specialist"
                  onClick={() => {
                    setPath('specialist-agent')
                    setStep(2)
                  }}
                />
              </div>
            </section>
            <section className="space-y-3">
              <h3 className="text-sm font-semibold text-foreground">Context</h3>
              <div className="grid gap-3 sm:grid-cols-3">
                <OptionCard
                  title="Guidance"
                  description="Human-owned strategy and standards; no upstream agent writers."
                  kind="guidance"
                  onClick={() => {
                    setContextKind('guidance')
                    setPath('context')
                    setStep(2)
                  }}
                />
                <OptionCard
                  title="Document"
                  description="Single-writer living artifact."
                  kind="document"
                  onClick={() => {
                    setContextKind('document')
                    setPath('context')
                    setStep(2)
                  }}
                />
                <OptionCard
                  title="Collection"
                  description="Multi-writer stream or keyed table of items."
                  kind="collection"
                  onClick={() => {
                    setContextKind('collection')
                    setPath('context')
                    setStep(2)
                  }}
                />
              </div>
            </section>
            <section className="space-y-3">
              <h3 className="text-sm font-semibold text-foreground">Connector</h3>
              <OptionCard
                title="Connector"
                description="Directional Pull / Push integration with an external tool."
                kind="connector"
                onClick={() => {
                  setPath('connector')
                  setStep(2)
                }}
              />
            </section>
          </div>
        ) : null}

        {path === 'basic-agent' && step === 2 ? (
          <TemplatePickGrid
            templates={basicAgentTemplates}
            blankLabel="None of these — start from scratch."
            onBlank={() => {
              applyBasicTemplate(null)
              setStep(3)
            }}
            onPick={(tpl) => {
              applyBasicTemplate(tpl)
              setName(tpl.name)
              setDescription(tpl.description || '')
              setStep(3)
            }}
          />
        ) : null}

        {path === 'basic-agent' && step === 3 ? (
          <div className="space-y-4">
            <WizardFields
              name={name}
              nameLabel="Name"
              description={description}
              department={department}
              onNameChange={setName}
              onDescriptionChange={setDescription}
              onDepartmentChange={setDepartment}
            />
            <div className="space-y-2">
              <Label htmlFor="wiz-model">Model</Label>
              <select
                id="wiz-model"
                className={selectClassName}
                value={model}
                onChange={(e) => setModel(e.target.value)}
              >
                {modelOptions.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label || m.id}
                  </option>
                ))}
              </select>
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={allowInternet}
                onChange={(e) => setAllowInternet(e.target.checked)}
              />
              Allow internet access
            </label>
            <div className="space-y-2">
              <Label htmlFor="wiz-prompt">Prompt</Label>
              <Textarea
                id="wiz-prompt"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                rows={4}
              />
            </div>
            <div className="space-y-2 rounded-lg border border-border p-3">
              <Label className="text-xs text-muted-foreground">Recommended connections</Label>
              <MissingPathNotes paths={missingRecommendedPaths} />
              <div className="space-y-2">
                <span className="text-sm font-medium">Inputs (contexts)</span>
                <WizardContextChecklist
                  nodes={contextNodes}
                  selected={inputContextIds}
                  onToggle={toggleInputContext}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="wiz-output">Output context</Label>
                <select
                  id="wiz-output"
                  className={selectClassName}
                  value={outputContextId}
                  onChange={(e) => setOutputContextId(e.target.value)}
                >
                  <option value="">Leave unwired</option>
                  {outputEligibleContexts.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.path ? `${n.path} — ` : ''}
                      {n.title}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <CreateRow submitting={submitting} onCreate={handleCreate} />
          </div>
        ) : null}

        {path === 'specialist-agent' && step === 2 ? (
          <div className="space-y-3">
            <OptionCard
              title="Tavus Conversation"
              description="Live video/voice embed for inbound or in-product conversations."
              kind="agent-specialist"
              onClick={() => {
                setStep(3)
                applyTavusPreset(specialistPresets[0] ?? null)
              }}
            />
          </div>
        ) : null}

        {path === 'specialist-agent' && step === 3 ? (
          <div className="space-y-4">
            <WizardPresetButtons
              presets={specialistPresets}
              selectedSlug={selectedTemplate?.slug ?? null}
              onSelect={(tpl) => applyTavusPreset(tpl)}
              onBlank={() => applyTavusPreset(null)}
            />
            <WizardFields
              name={name}
              nameLabel="Name"
              description={description}
              department={department}
              onNameChange={setName}
              onDescriptionChange={setDescription}
              onDepartmentChange={setDepartment}
            />
            <div className="space-y-2">
              <Label htmlFor="wiz-max-duration">Max duration (seconds)</Label>
              <Input
                id="wiz-max-duration"
                type="number"
                min={60}
                value={maxDurationSec}
                onChange={(e) => setMaxDurationSec(Number(e.target.value) || 900)}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="wiz-greeting">Greeting</Label>
              <Input
                id="wiz-greeting"
                value={greeting}
                onChange={(e) => setGreeting(e.target.value)}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="wiz-tavus-prompt">Prompt</Label>
              <Textarea
                id="wiz-tavus-prompt"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                rows={4}
              />
            </div>
            <div className="space-y-2 rounded-lg border border-border p-3">
              <Label className="text-xs text-muted-foreground">Slot-constrained connections</Label>
              <MissingPathNotes paths={missingRecommendedPaths} />
              <div className="space-y-2">
                <Label htmlFor="wiz-knowledge">Knowledge context (input)</Label>
                <select
                  id="wiz-knowledge"
                  className={selectClassName}
                  value={knowledgeContextId}
                  onChange={(e) => setKnowledgeContextId(e.target.value)}
                >
                  <option value="">Leave unwired</option>
                  {knowledgeContexts.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.path ? `${n.path} — ` : ''}
                      {n.title}
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-2">
                <Label htmlFor="wiz-transcript">Transcript collection (output)</Label>
                <select
                  id="wiz-transcript"
                  className={selectClassName}
                  value={transcriptCollectionId}
                  onChange={(e) => setTranscriptCollectionId(e.target.value)}
                >
                  <option value="">Leave unwired</option>
                  {collectionContexts.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.path ? `${n.path} — ` : ''}
                      {n.title}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <CreateRow submitting={submitting} onCreate={handleCreate} />
          </div>
        ) : null}

        {path === 'context' && step === 2 ? (
          <TemplatePickGrid
            templates={contextTemplatesForKind}
            blankLabel="None of these — start from scratch."
            onBlank={() => {
              applyContextTemplate(null)
              setStep(3)
            }}
            onPick={(tpl) => {
              applyContextTemplate(tpl)
              setName(tpl.name)
              setDescription(tpl.description || '')
              setStep(3)
            }}
          />
        ) : null}

        {path === 'context' && step === 3 ? (
          <div className="space-y-4">
            <p className="text-sm text-muted-foreground">
              Creating{' '}
              <span className={NODE_KIND_CLASS[contextKind].text}>
                {NODE_KIND_LABEL[contextKind]}
              </span>
            </p>
            <WizardFields
              name={name}
              nameLabel="Title"
              description={description}
              department={department}
              onNameChange={setName}
              onDescriptionChange={setDescription}
              onDepartmentChange={setDepartment}
            />
            {contextKind === 'collection' ? (
              <div className="space-y-2">
                <Label>Collection mode</Label>
                <div className="grid gap-2 sm:grid-cols-2">
                  <button
                    type="button"
                    className={cn(
                      'rounded-lg border border-border p-3 text-left text-sm transition-colors hover:bg-accent',
                      collectionMode === 'append_only' && 'border-primary ring-2 ring-ring/30',
                    )}
                    onClick={() => setCollectionMode('append_only')}
                  >
                    <span className="font-medium">Append-only</span>
                    <p className="text-muted-foreground">
                      Immutable event or transcript stream.
                    </p>
                  </button>
                  <button
                    type="button"
                    className={cn(
                      'rounded-lg border border-border p-3 text-left text-sm transition-colors hover:bg-accent',
                      collectionMode === 'keyed' && 'border-primary ring-2 ring-ring/30',
                    )}
                    onClick={() => setCollectionMode('keyed')}
                  >
                    <span className="font-medium">Keyed</span>
                    <p className="text-muted-foreground">Stateful records updated in place.</p>
                  </button>
                </div>
              </div>
            ) : null}
            {contextKind === 'document' || contextKind === 'guidance' ? (
              <div className="space-y-2">
                <Label htmlFor="wiz-markdown">Starter markdown</Label>
                <Textarea
                  id="wiz-markdown"
                  value={markdown}
                  onChange={(e) => setMarkdown(e.target.value)}
                  rows={6}
                />
              </div>
            ) : null}
            <CreateRow submitting={submitting} onCreate={handleCreate} />
          </div>
        ) : null}

        {path === 'connector' && step === 2 ? (
          <div className="space-y-4">
            <div className="space-y-2">
              <Label htmlFor="wiz-connector-search">Search connectors…</Label>
              <Input
                id="wiz-connector-search"
                placeholder="Search connectors…"
                value={connectorSearch}
                onChange={(e) => setConnectorSearch(e.target.value)}
              />
            </div>
            {projectProviderIds.size > 0 && otherProviders.length > 0 ? (
              <>
                <div className="space-y-2">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-medium">In this project</span>
                    <Badge variant="secondary">In this project</Badge>
                  </div>
                  <ConnectorProviderGrid
                    providers={inProjectProviders}
                    onSelect={(id) => {
                      setConnectorProviderId(id)
                      const spec = getConnectorProvider(id)!
                      const dir =
                        spec.directions.length === 1 ? spec.directions[0] : spec.directions[0]
                      setConnectorDirection(dir)
                      setStep(3)
                    }}
                  />
                </div>
                {otherProviders.length ? (
                  <div className="space-y-2">
                    <span className="text-sm font-medium text-muted-foreground">All providers</span>
                    <ConnectorProviderGrid
                      providers={otherProviders}
                      onSelect={(id) => {
                        setConnectorProviderId(id)
                        const spec = getConnectorProvider(id)!
                        const dir =
                          spec.directions.length === 1 ? spec.directions[0] : spec.directions[0]
                        setConnectorDirection(dir)
                        setStep(3)
                      }}
                    />
                  </div>
                ) : null}
              </>
            ) : (
              <ConnectorProviderGrid
                providers={filteredConnectorProviders}
                onSelect={(id) => {
                  setConnectorProviderId(id)
                  const spec = getConnectorProvider(id)!
                  const dir =
                    spec.directions.length === 1 ? spec.directions[0] : spec.directions[0]
                  setConnectorDirection(dir)
                  setStep(3)
                }}
              />
            )}
          </div>
        ) : null}

        {path === 'connector' && step === 3 && connectorProvider ? (
          <div className="space-y-4">
            <div className="space-y-2">
              <Label>Direction</Label>
              <div className="flex flex-wrap gap-2">
                {connectorProvider.directions.map((dir) => (
                  <Button
                    key={dir}
                    type="button"
                    variant={connectorDirection === dir ? 'default' : 'outline'}
                    size="sm"
                    onClick={() => setConnectorDirection(dir)}
                  >
                    {dir === 'pull' ? 'Pull' : 'Push'}
                    <span className="ml-1 text-xs opacity-80">
                      {dir === 'pull' ? 'Inbound' : 'Outbound'}
                    </span>
                  </Button>
                ))}
              </div>
            </div>

            {connectorDirection &&
            isSpecialistConnector(connectorProvider.id, connectorDirection) ? (
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Specialist connector</CardTitle>
                  <CardDescription>
                    This creates a single dedicated {connectorProvider.label}{' '}
                    {connectorDirection === 'pull' ? 'Pull' : 'Push'} connector node with deterministic
                    ingestion — no paired LLM agent on the canvas.
                  </CardDescription>
                </CardHeader>
              </Card>
            ) : connectorDirection ? (
              <div className="space-y-2">
                <Label>Paired agent template</Label>
                <TemplatePickGrid
                  templates={connectorMcpAgentTemplates}
                  blankTitle="Blank agent"
                  blankLabel="Start with a blank agent and refine its prompt in the drawer."
                  onBlank={() => {
                    prepareConnectorStep4(null, true)
                    setStep(4)
                  }}
                  onPick={(tpl) => {
                    prepareConnectorStep4(tpl, false)
                    setStep(4)
                  }}
                />
              </div>
            ) : null}

            {specialistConnectorMode ? (
              <Button
                type="button"
                className="w-full"
                onClick={() => {
                  const tpl =
                    templates.find((t) => t.slug === `connector-${connectorProvider.id}-pull`) ??
                    null
                  prepareConnectorStep4(tpl, false)
                  setStep(4)
                }}
              >
                Continue
              </Button>
            ) : null}
          </div>
        ) : null}

        {path === 'connector' && step === 4 && connectorProvider && connectorDirection ? (
          <div className="space-y-4">
            <div className="space-y-2">
              <Label htmlFor="wiz-connector-name">Connector name</Label>
              <Input
                id="wiz-connector-name"
                value={connectorName}
                onChange={(e) => setConnectorName(e.target.value)}
              />
            </div>
            <WizardFields
              name={name}
              nameLabel="Description"
              description={description}
              department={department}
              onNameChange={setName}
              onDescriptionChange={setDescription}
              onDepartmentChange={setDepartment}
              hideName
            />
            <div className="space-y-2">
              <Label htmlFor="wiz-secret">Connection secret</Label>
              <select
                id="wiz-secret"
                className={selectClassName}
                value={secretId}
                onChange={(e) => setSecretId(e.target.value)}
              >
                <option value="">Leave unbound (Off)</option>
                {secrets.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name}
                  </option>
                ))}
              </select>
            </div>
            {!secretId ? <UnboundSecretBanner /> : null}

            {(connectorProvider.fieldsByDirection[connectorDirection] ?? []).map((field) => (
              <WizardBespokeField
                key={field.key}
                field={field}
                value={bespokeValues[field.key] ?? ''}
                onChange={(value) =>
                  setBespokeValues((prev) => ({ ...prev, [field.key]: value }))
                }
              />
            ))}

            {specialistConnectorMode ? (
              <div className="space-y-2">
                <Label htmlFor="wiz-conn-target">Target context (output)</Label>
                <MissingPathNotes paths={missingRecommendedPaths} />
                <select
                  id="wiz-conn-target"
                  className={selectClassName}
                  value={connectorTargetContextId}
                  onChange={(e) => setConnectorTargetContextId(e.target.value)}
                >
                  <option value="">Leave unwired</option>
                  {outputEligibleContexts.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.path ? `${n.path} — ` : ''}
                      {n.title}
                    </option>
                  ))}
                </select>
              </div>
            ) : (
              <>
                <div className="space-y-2">
                  <Label htmlFor="wiz-paired-name">Paired agent name</Label>
                  <Input
                    id="wiz-paired-name"
                    value={pairedAgentName}
                    onChange={(e) => setPairedAgentName(e.target.value)}
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="wiz-paired-prompt">Agent prompt</Label>
                  <Textarea
                    id="wiz-paired-prompt"
                    value={pairedPrompt}
                    onChange={(e) => setPairedPrompt(e.target.value)}
                    rows={4}
                  />
                </div>
                {connectorDirection === 'pull' ? (
                  <div className="space-y-2">
                    <Label htmlFor="wiz-pull-target">Target context (output)</Label>
                    <MissingPathNotes paths={missingRecommendedPaths} />
                    <select
                      id="wiz-pull-target"
                      className={selectClassName}
                      value={connectorTargetContextId}
                      onChange={(e) => setConnectorTargetContextId(e.target.value)}
                    >
                      <option value="">Leave unwired</option>
                      {outputEligibleContexts.map((n) => (
                        <option key={n.id} value={n.id}>
                          {n.path ? `${n.path} — ` : ''}
                          {n.title}
                        </option>
                      ))}
                    </select>
                  </div>
                ) : (
                  <div className="space-y-2">
                    <Label htmlFor="wiz-push-source">Source context (input)</Label>
                    <MissingPathNotes paths={missingRecommendedPaths} />
                    <select
                      id="wiz-push-source"
                      className={selectClassName}
                      value={connectorSourceContextId}
                      onChange={(e) => setConnectorSourceContextId(e.target.value)}
                    >
                      <option value="">Leave unwired</option>
                      {contextNodes.map((n) => (
                        <option key={n.id} value={n.id}>
                          {n.path ? `${n.path} — ` : ''}
                          {n.title}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
              </>
            )}

            <CreateRow submitting={submitting} onCreate={handleCreate} />
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}

function CreateRow({
  submitting,
  onCreate,
}: {
  submitting: boolean
  onCreate: () => void
}) {
  return (
    <Button type="button" className="w-full" disabled={submitting} onClick={onCreate}>
      {submitting ? 'Creating…' : 'Create'}
    </Button>
  )
}

function WizardFields({
  name,
  nameLabel,
  description,
  department,
  onNameChange,
  onDescriptionChange,
  onDepartmentChange,
  hideName,
}: {
  name: string
  nameLabel: string
  description: string
  department: string
  onNameChange: (v: string) => void
  onDescriptionChange: (v: string) => void
  onDepartmentChange: (v: string) => void
  hideName?: boolean
}) {
  return (
    <>
      {!hideName ? (
        <div className="space-y-2">
          <Label htmlFor="wiz-name">{nameLabel}</Label>
          <Input
            id="wiz-name"
            value={name}
            onChange={(e) => onNameChange(e.target.value)}
            autoComplete="off"
          />
        </div>
      ) : null}
      <div className="space-y-2">
        <Label htmlFor="wiz-description">Description</Label>
        <Textarea
          id="wiz-description"
          value={description}
          onChange={(e) => onDescriptionChange(e.target.value)}
          rows={2}
        />
      </div>
      <div className="space-y-2">
        <Label htmlFor="wiz-department">Department</Label>
        <select
          id="wiz-department"
          className={selectClassName}
          value={department}
          onChange={(e) => onDepartmentChange(e.target.value)}
        >
          {DEPARTMENT_ORDER.map((key) => (
            <option key={key} value={key}>
              {DEPARTMENT_LABEL[key]}
            </option>
          ))}
        </select>
      </div>
    </>
  )
}

function WizardContextChecklist({
  nodes,
  selected,
  onToggle,
}: {
  nodes: ExistingGraphNode[]
  selected: string[]
  onToggle: (id: string) => void
}) {
  if (!nodes.length) {
    return <p className="text-sm text-muted-foreground">No contexts on the graph yet.</p>
  }
  return (
    <ul className="max-h-40 space-y-1 overflow-y-auto rounded-md border border-border p-2">
      {nodes.map((n) => (
        <li key={n.id}>
          <label className="flex cursor-pointer items-start gap-2 text-sm">
            <input
              type="checkbox"
              checked={selected.includes(n.id)}
              onChange={() => onToggle(n.id)}
            />
            <span>
              {n.path ? (
                <span className="text-muted-foreground">{n.path} — </span>
              ) : null}
              {n.title}
            </span>
          </label>
        </li>
      ))}
    </ul>
  )
}

function WizardPresetButtons({
  presets,
  selectedSlug,
  onSelect,
  onBlank,
}: {
  presets: NodeTemplate[]
  selectedSlug: string | null
  onSelect: (tpl: NodeTemplate) => void
  onBlank: () => void
}) {
  return (
    <div className="flex flex-wrap gap-2">
      {presets.map((tpl) => (
        <Button
          key={tpl.slug}
          type="button"
          size="sm"
          variant={selectedSlug === tpl.slug ? 'default' : 'outline'}
          onClick={() => onSelect(tpl)}
        >
          {tpl.name}
        </Button>
      ))}
      <Button
        type="button"
        size="sm"
        variant={selectedSlug === null ? 'secondary' : 'ghost'}
        className={cn(
          'border border-dashed border-border font-normal',
          selectedSlug !== null && 'text-muted-foreground hover:text-foreground',
        )}
        onClick={onBlank}
      >
        Blank
      </Button>
    </div>
  )
}

function ConnectorProviderGrid({
  providers,
  onSelect,
}: {
  providers: readonly (typeof CONNECTOR_CATALOG)[number][]
  onSelect: (id: ConnectorProviderId) => void
}) {
  if (!providers.length) {
    return <p className="text-sm text-muted-foreground">No connectors match your search.</p>
  }
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      {providers.map((spec) => (
        <button
          key={spec.id}
          type="button"
          onClick={() => onSelect(spec.id)}
          className="rounded-xl border border-border bg-card p-3 text-left transition-colors hover:bg-accent"
        >
          <span className="text-sm font-medium">{spec.label}</span>
          <p className="text-xs text-muted-foreground">{spec.description}</p>
        </button>
      ))}
    </div>
  )
}

function WizardBespokeField({
  field,
  value,
  onChange,
}: {
  field: import('@/lib/connector-catalog').ConnectorBespokeField
  value: string
  onChange: (value: string) => void
}) {
  return (
    <div className="space-y-2">
      <Label htmlFor={`wiz-bespoke-${field.key}`}>{field.label}</Label>
      {field.type === 'select' ? (
        <select
          id={`wiz-bespoke-${field.key}`}
          className={selectClassName}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        >
          {(field.options ?? []).map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      ) : (
        <Input
          id={`wiz-bespoke-${field.key}`}
          type={field.type === 'number' ? 'number' : 'text'}
          placeholder={field.placeholder}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      {field.helperText ? (
        <p className="text-xs text-muted-foreground">{field.helperText}</p>
      ) : null}
    </div>
  )
}