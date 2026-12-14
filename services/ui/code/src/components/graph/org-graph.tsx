import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  addEdge,
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  MiniMap,
  Panel,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
  type Connection,
  type OnNodeDrag,
} from '@xyflow/react'
import { BroomSparklesIcon, PlusIcon } from 'lucide-react'
import { toast } from 'sonner'
import '@xyflow/react/dist/style.css'

import {
  DepartmentLanes,
  laneDepartmentKey,
  type LaneBoundaryDragContext,
  type LaneExtra,
} from '@/components/graph/department-lanes'
import { GraphNodeCard, type GraphFlowNode } from '@/components/graph/graph-node'
import { GRID, LANE_GAP, layoutGraph } from '@/components/graph/layout-graph'
import {
  RoutedStepEdge,
  type EdgeSlot,
  type RoutePoint,
  type RoutedStepEdge as RoutedStepFlowEdge,
} from '@/components/graph/routed-step-edge'
import { Button } from '@/components/ui/button'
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import {
  DEPARTMENT_LABEL,
  DEPARTMENT_ORDER,
  type CollectionMode,
  type NodeKind,
  type PermissionLevel,
  type RunStatus,
} from '@/lib/graph-types'

const nodeTypes = { graphNode: GraphNodeCard }
const edgeTypes = { routedStep: RoutedStepEdge }
const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

const selectClassName =
  'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50'

const DEPARTMENT_OPTIONS = [...DEPARTMENT_ORDER]

function slugify(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
}

async function parseApiError(res: Response): Promise<string> {
  const data = (await res.json()) as { detail?: string }
  return data.detail || `HTTP ${res.status}`
}

export type OrgGraphProps = {
  onSelectNode?: (node: GraphFlowNode) => void
}

type GraphApiNode = {
  id: string
  node_type: 'context' | 'agent'
  kind: NodeKind
  slug?: string
  title: string
  subtitle?: string
  description?: string
  status?: RunStatus
  schema_ref?: string | null
  department?: string
  is_enabled?: boolean
  open_flag_count?: number
  collection_mode?: CollectionMode | null
  effective_permission?: PermissionLevel
  x: number
  y: number
}

type GraphApiEdge = {
  id: string
  source: string
  target: string
  animated?: boolean
  points?: RoutePoint[]
}

type GraphApiResponse = {
  nodes: GraphApiNode[]
  edges: GraphApiEdge[]
}

async function loadGraph(): Promise<GraphApiResponse> {
  await fetch(`${apiBase}/v1/seed/dogfood`, { method: 'POST' })
  const res = await fetch(`${apiBase}/v1/graph`)
  const data = (await res.json()) as GraphApiResponse & { detail?: string }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
  return data
}

function toFlowNodes(nodes: GraphApiNode[]): GraphFlowNode[] {
  return nodes.map((node) => ({
    id: node.id,
    type: 'graphNode',
    position: { x: node.x, y: node.y },
    data: {
      kind: node.kind,
      title: node.title,
      subtitle: node.subtitle,
      description: node.description,
      status: node.status,
      schemaRef: node.schema_ref ?? undefined,
      department: node.department,
      nodeType: node.node_type,
      slug: node.slug,
      isEnabled: node.is_enabled,
      openFlagCount: node.open_flag_count,
      collectionMode: node.collection_mode,
      effectivePermission: node.effective_permission,
    },
  }))
}

type NewNodeDialogProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCreated: () => Promise<void>
  initialPosition?: { x: number; y: number } | null
}

function NewNodeDialog({ open, onOpenChange, onCreated, initialPosition }: NewNodeDialogProps) {
  const [tab, setTab] = useState<'agent' | 'context'>('agent')
  const [submitting, setSubmitting] = useState(false)
  const [agentName, setAgentName] = useState('')
  const [agentSlug, setAgentSlug] = useState('')
  const [agentSlugTouched, setAgentSlugTouched] = useState(false)
  const [agentDescription, setAgentDescription] = useState('')
  const [agentDepartment, setAgentDepartment] = useState<string>('engineering')
  const [executorKind, setExecutorKind] = useState<'llm' | 'python_connector'>('llm')
  const [agentPrompt, setAgentPrompt] = useState('')
  const [ctxTitle, setCtxTitle] = useState('')
  const [ctxPath, setCtxPath] = useState('')
  const [ctxPathTouched, setCtxPathTouched] = useState(false)
  const [ctxDescription, setCtxDescription] = useState('')
  const [ctxDepartment, setCtxDepartment] = useState<string>('engineering')
  const [ctxNodeKind, setCtxNodeKind] = useState<'document' | 'collection' | 'guidance'>('document')
  const [ctxCollectionMode, setCtxCollectionMode] = useState<CollectionMode>('append_only')
  const [ctxMarkdown, setCtxMarkdown] = useState('')

  const resetForm = useCallback(() => {
    setTab('agent')
    setSubmitting(false)
    setAgentName('')
    setAgentSlug('')
    setAgentSlugTouched(false)
    setAgentDescription('')
    setAgentDepartment('engineering')
    setExecutorKind('llm')
    setAgentPrompt('')
    setCtxTitle('')
    setCtxPath('')
    setCtxPathTouched(false)
    setCtxDescription('')
    setCtxDepartment('engineering')
    setCtxNodeKind('document')
    setCtxCollectionMode('append_only')
    setCtxMarkdown('')
  }, [])

  useEffect(() => {
    if (open) resetForm()
  }, [open, resetForm])

  useEffect(() => {
    if (!agentSlugTouched) {
      setAgentSlug(slugify(agentName))
    }
  }, [agentName, agentSlugTouched])

  useEffect(() => {
    if (!ctxPathTouched) {
      const segment = slugify(ctxTitle)
      setCtxPath(segment ? `${ctxDepartment}/${segment}` : '')
    }
  }, [ctxTitle, ctxDepartment, ctxPathTouched])

  const handleCreate = useCallback(async () => {
    setSubmitting(true)
    try {
      if (tab === 'agent') {
        const name = agentName.trim()
        const slug = agentSlug.trim()
        if (!name || !slug) {
          toast.error('Name and slug are required.')
          return
        }
        const res = await fetch(`${apiBase}/v1/agents`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name,
            slug,
            description: agentDescription.trim(),
            department: agentDepartment,
            executor_kind: executorKind,
            model: 'claude-sonnet-4-6',
            prompt: agentPrompt.trim() || `You are ${name}.`,
            ...(initialPosition
              ? { x: initialPosition.x, y: initialPosition.y }
              : {}),
          }),
        })
        if (!res.ok) {
          toast.error(await parseApiError(res))
          return
        }
        toast.success(`Created agent “${name}”.`)
      } else {
        const title = ctxTitle.trim()
        const path = ctxPath.trim()
        if (!title || !path) {
          toast.error('Title and path are required.')
          return
        }
        if (ctxNodeKind === 'collection' && !ctxCollectionMode) {
          toast.error('Collection mode is required for collections.')
          return
        }
        const body: Record<string, unknown> = {
          title,
          path,
          description: ctxDescription.trim(),
          department: ctxDepartment,
          node_kind: ctxNodeKind,
          markdown: ctxMarkdown.trim() || `# ${title}\n`,
        }
        if (ctxNodeKind === 'collection') {
          body.collection_mode = ctxCollectionMode
        }
        if (initialPosition) {
          body.x = initialPosition.x
          body.y = initialPosition.y
        }
        const res = await fetch(`${apiBase}/v1/contexts`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        })
        if (!res.ok) {
          toast.error(await parseApiError(res))
          return
        }
        toast.success(`Created context “${title}”.`)
      }
      onOpenChange(false)
      await onCreated()
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Could not create node')
    } finally {
      setSubmitting(false)
    }
  }, [
    agentDescription,
    agentDepartment,
    agentName,
    agentPrompt,
    agentSlug,
    ctxCollectionMode,
    ctxDepartment,
    ctxDescription,
    ctxMarkdown,
    ctxNodeKind,
    ctxPath,
    ctxTitle,
    executorKind,
    initialPosition,
    onCreated,
    onOpenChange,
    tab,
  ])

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-screen overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>New node</DialogTitle>
          <DialogDescription>
            Add an agent or connector to the graph, or create a document, collection, or guidance context.
          </DialogDescription>
        </DialogHeader>
        <Tabs value={tab} onValueChange={(value) => setTab(value as 'agent' | 'context')}>
          <TabsList className="w-full">
            <TabsTrigger value="agent" className="flex-1">
              Agent / Connector
            </TabsTrigger>
            <TabsTrigger value="context" className="flex-1">
              Context
            </TabsTrigger>
          </TabsList>
          <TabsContent value="agent" className="space-y-4 pt-2">
            <div className="space-y-2">
              <Label htmlFor="new-agent-name">Name</Label>
              <Input
                id="new-agent-name"
                value={agentName}
                onChange={(e) => setAgentName(e.target.value)}
                placeholder="Security Reviewer"
                autoComplete="off"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-agent-slug">Slug</Label>
              <Input
                id="new-agent-slug"
                value={agentSlug}
                onChange={(e) => {
                  setAgentSlugTouched(true)
                  setAgentSlug(e.target.value)
                }}
                placeholder="security-reviewer"
                autoComplete="off"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-agent-description">Description</Label>
              <Textarea
                id="new-agent-description"
                value={agentDescription}
                onChange={(e) => setAgentDescription(e.target.value)}
                rows={2}
                placeholder="What this agent does on the canvas"
              />
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="new-agent-department">Department</Label>
                <select
                  id="new-agent-department"
                  className={selectClassName}
                  value={agentDepartment}
                  onChange={(e) => setAgentDepartment(e.target.value)}
                >
                  {DEPARTMENT_OPTIONS.map((key) => (
                    <option key={key} value={key}>
                      {DEPARTMENT_LABEL[key]}
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-2">
                <Label htmlFor="new-agent-executor">Type</Label>
                <select
                  id="new-agent-executor"
                  className={selectClassName}
                  value={executorKind}
                  onChange={(e) => setExecutorKind(e.target.value as 'llm' | 'python_connector')}
                >
                  <option value="llm">LLM agent</option>
                  <option value="python_connector">Python connector</option>
                </select>
              </div>
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-agent-prompt">Prompt</Label>
              <Textarea
                id="new-agent-prompt"
                value={agentPrompt}
                onChange={(e) => setAgentPrompt(e.target.value)}
                rows={4}
                placeholder="System instructions for the agent"
              />
            </div>
          </TabsContent>
          <TabsContent value="context" className="space-y-4 pt-2">
            <div className="space-y-2">
              <Label htmlFor="new-ctx-title">Title</Label>
              <Input
                id="new-ctx-title"
                value={ctxTitle}
                onChange={(e) => setCtxTitle(e.target.value)}
                placeholder="Security Standards"
                autoComplete="off"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-ctx-path">Path</Label>
              <Input
                id="new-ctx-path"
                value={ctxPath}
                onChange={(e) => {
                  setCtxPathTouched(true)
                  setCtxPath(e.target.value)
                }}
                placeholder="engineering/security-standards"
                autoComplete="off"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-ctx-description">Description</Label>
              <Textarea
                id="new-ctx-description"
                value={ctxDescription}
                onChange={(e) => setCtxDescription(e.target.value)}
                rows={2}
              />
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="new-ctx-department">Department</Label>
                <select
                  id="new-ctx-department"
                  className={selectClassName}
                  value={ctxDepartment}
                  onChange={(e) => setCtxDepartment(e.target.value)}
                >
                  {DEPARTMENT_OPTIONS.map((key) => (
                    <option key={key} value={key}>
                      {DEPARTMENT_LABEL[key]}
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-2">
                <Label htmlFor="new-ctx-kind">Kind</Label>
                <select
                  id="new-ctx-kind"
                  className={selectClassName}
                  value={ctxNodeKind}
                  onChange={(e) =>
                    setCtxNodeKind(e.target.value as 'document' | 'collection' | 'guidance')
                  }
                >
                  <option value="document">Document</option>
                  <option value="collection">Collection</option>
                  <option value="guidance">Guidance</option>
                </select>
              </div>
            </div>
            {ctxNodeKind === 'collection' ? (
              <div className="space-y-2">
                <Label htmlFor="new-ctx-collection-mode">Collection mode</Label>
                <select
                  id="new-ctx-collection-mode"
                  className={selectClassName}
                  value={ctxCollectionMode}
                  onChange={(e) => setCtxCollectionMode(e.target.value as CollectionMode)}
                >
                  <option value="append_only">Append-only</option>
                  <option value="keyed">Keyed</option>
                </select>
              </div>
            ) : null}
            {ctxNodeKind !== 'collection' ? (
              <div className="space-y-2">
                <Label htmlFor="new-ctx-markdown">Markdown</Label>
                <Textarea
                  id="new-ctx-markdown"
                  value={ctxMarkdown}
                  onChange={(e) => setCtxMarkdown(e.target.value)}
                  rows={5}
                  placeholder="# Title\n\nInitial content…"
                />
              </div>
            ) : null}
          </TabsContent>
        </Tabs>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={submitting}>
            Cancel
          </Button>
          <Button type="button" onClick={() => void handleCreate()} disabled={submitting}>
            {submitting ? 'Creating…' : 'Create'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function toFlowEdges(
  edges: GraphApiEdge[],
  onRouteCommit: RoutedStepFlowEdge['data'] extends infer Data
    ? Data extends { onRouteCommit?: infer Commit }
      ? Commit
      : never
    : never,
): RoutedStepFlowEdge[] {
  return edges.map((edge) => ({
    id: edge.id,
    source: edge.source,
    target: edge.target,
    animated: true,
    type: 'routedStep',
    data: {
      points: edge.points ?? [],
      onRouteCommit,
    },
  }))
}

const LANE_EXTRA_STORAGE_KEY = 'aiorg:lane-extra:default'

function loadLaneExtra(): LaneExtra {
  try {
    const raw = window.localStorage.getItem(LANE_EXTRA_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object') return {}
    const result: LaneExtra = {}
    for (const [key, value] of Object.entries(parsed)) {
      if (!value || typeof value !== 'object') continue
      const entry = value as { top?: unknown; bottom?: unknown }
      const top = typeof entry.top === 'number' && Number.isFinite(entry.top) && entry.top > 0 ? entry.top : 0
      const bottom =
        typeof entry.bottom === 'number' && Number.isFinite(entry.bottom) && entry.bottom > 0 ? entry.bottom : 0
      if (top > 0 || bottom > 0) result[key] = { top, bottom }
    }
    return result
  } catch {
    return {}
  }
}

function saveLaneExtra(extra: LaneExtra) {
  try {
    const cleaned: LaneExtra = {}
    for (const [key, value] of Object.entries(extra)) {
      const top = Math.max(0, value.top ?? 0)
      const bottom = Math.max(0, value.bottom ?? 0)
      if (top > 0 || bottom > 0) cleaned[key] = { top, bottom }
    }
    if (Object.keys(cleaned).length === 0) {
      window.localStorage.removeItem(LANE_EXTRA_STORAGE_KEY)
    } else {
      window.localStorage.setItem(LANE_EXTRA_STORAGE_KEY, JSON.stringify(cleaned))
    }
  } catch {
    // Ignore storage errors (private browsing / quota).
  }
}

type BoundaryDragSnapshot = {
  nodes: GraphFlowNode[]
  edges: RoutedStepFlowEdge[]
  laneExtra: LaneExtra
}

function computeBoundaryDrag(
  snapshot: BoundaryDragSnapshot,
  ctx: LaneBoundaryDragContext,
  rawDeltaY: number,
) {
  const snappedDy = Math.round(rawDeltaY / GRID) * GRID
  const lane = ctx.lanes[ctx.laneIndex]
  if (!lane) {
    return {
      appliedDy: 0,
      nodes: snapshot.nodes,
      edges: snapshot.edges,
      laneExtra: snapshot.laneExtra,
      shiftedNodeIds: new Set<string>(),
      shiftedEdgePairs: new Set<string>(),
    }
  }

  let appliedDy = 0
  let shiftedLanes = new Set<string>()
  const nextExtra: LaneExtra = { ...snapshot.laneExtra }
  const currentLaneExtra = snapshot.laneExtra[ctx.laneId] ?? {}

  if (ctx.edge === 'bottom') {
    const startBottom = lane.y + lane.height
    const startExtraBottom = Math.max(0, startBottom - lane.contentBottom)
    const nextLane = ctx.lanes[ctx.laneIndex + 1]
    const gapPull = nextLane
      ? Math.ceil((lane.contentBottom + LANE_GAP - nextLane.y) / GRID) * GRID
      : 0
    const minDy = Math.min(-startExtraBottom, gapPull)
    appliedDy = Math.max(minDy, snappedDy)
    const nextBottomExtra = Math.max(0, startExtraBottom + appliedDy)
    nextExtra[ctx.laneId] = { ...currentLaneExtra, bottom: nextBottomExtra }
    shiftedLanes = new Set(ctx.lanes.slice(ctx.laneIndex + 1).map((item) => item.id))
  } else {
    const startTop = lane.y
    const startExtraTop = Math.max(0, lane.contentTop - startTop)
    const prevLane = ctx.lanes[ctx.laneIndex - 1]
    const prevBottom = prevLane ? prevLane.y + prevLane.height : null
    const gapPull =
      prevBottom !== null
        ? Math.floor((lane.contentTop - LANE_GAP - prevBottom) / GRID) * GRID
        : 0
    const maxDy = Math.max(startExtraTop, gapPull)
    appliedDy = Math.min(maxDy, snappedDy)
    const nextTopExtra = Math.max(0, startExtraTop - appliedDy)
    nextExtra[ctx.laneId] = { ...currentLaneExtra, top: nextTopExtra }
    shiftedLanes = new Set(ctx.lanes.slice(0, ctx.laneIndex).map((item) => item.id))
  }

  const shiftedNodeIds = new Set<string>()
  const nextNodes =
    appliedDy === 0 || shiftedLanes.size === 0
      ? snapshot.nodes
      : snapshot.nodes.map((node) => {
          if (!shiftedLanes.has(laneDepartmentKey(node))) return node
          shiftedNodeIds.add(node.id)
          return {
            ...node,
            position: { x: node.position.x, y: node.position.y + appliedDy },
          }
        })

  const shiftedEdgePairs = new Set<string>()
  const nextEdges =
    appliedDy === 0 || shiftedNodeIds.size === 0
      ? snapshot.edges
      : snapshot.edges.map((edge) => {
          const pts = edge.data?.points
          if (!pts?.length) return edge
          if (!shiftedNodeIds.has(edge.source) || !shiftedNodeIds.has(edge.target)) return edge
          shiftedEdgePairs.add(`${edge.source}:${edge.target}`)
          return {
            ...edge,
            data: {
              ...edge.data,
              points: pts.map((point) => ({ x: point.x, y: point.y + appliedDy })),
            },
          }
        })

  return {
    appliedDy,
    nodes: nextNodes,
    edges: nextEdges,
    laneExtra: nextExtra,
    shiftedNodeIds,
    shiftedEdgePairs,
  }
}

/**
 * Starter org graph loaded from the tenant database.
 * Custom node type, token colors, left→right DAG flow, Background/Controls/MiniMap chrome.
 */
function OrgGraphCanvas({ onSelectNode }: OrgGraphProps) {
  const queryClient = useQueryClient()
  const graphQuery = useQuery({ queryKey: ['graph'], queryFn: loadGraph })
  const [nodes, setNodes, onNodesChange] = useNodesState<GraphFlowNode>([])
  const [edges, setEdges, onEdgesChange] = useEdgesState<RoutedStepFlowEdge>([])
  const [laneExtra, setLaneExtra] = useState<LaneExtra>(() => loadLaneExtra())
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null)
  const [layingOut, setLayingOut] = useState(false)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [newNodeOpen, setNewNodeOpen] = useState(false)
  const [newNodePosition, setNewNodePosition] = useState<{ x: number; y: number } | null>(null)
  const [paneMenu, setPaneMenu] = useState<{
    clientX: number
    clientY: number
    flowX: number
    flowY: number
  } | null>(null)
  const boundaryDragRef = useRef<BoundaryDragSnapshot | null>(null)
  const { fitView, getNodes, screenToFlowPosition } = useReactFlow<GraphFlowNode>()

  const closePaneMenu = useCallback(() => setPaneMenu(null), [])

  const onMapContextMenu = useCallback(
    (event: { preventDefault(): void; clientX: number; clientY: number }) => {
      event.preventDefault()
      const flow = screenToFlowPosition({ x: event.clientX, y: event.clientY })
      setPaneMenu({
        clientX: event.clientX,
        clientY: event.clientY,
        flowX: Math.round(flow.x / GRID) * GRID,
        flowY: Math.round(flow.y / GRID) * GRID,
      })
    },
    [screenToFlowPosition],
  )

  const onRouteCommit = useCallback(
    (_edgeId: string, source: string, target: string, points: RoutePoint[]) => {
      void fetch(`${apiBase}/v1/graph/routes`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          routes: [{ source, target, points }],
        }),
      }).then((res) => {
        if (!res.ok) return
        queryClient.setQueryData<GraphApiResponse>(['graph'], (current) => {
          if (!current) return current
          return {
            ...current,
            edges: current.edges.map((item) =>
              item.source === source && item.target === target ? { ...item, points } : item,
            ),
          }
        })
      })
    },
    [queryClient],
  )

  useEffect(() => {
    if (!graphQuery.data) return
    setNodes(toFlowNodes(graphQuery.data.nodes))
    setEdges(toFlowEdges(graphQuery.data.edges, onRouteCommit))
  }, [graphQuery.data, onRouteCommit, setEdges, setNodes])

  const onConnect = useCallback(
    (params: Connection) =>
      setEdges((eds) =>
        addEdge({ ...params, type: 'routedStep', animated: true, data: { points: [], onRouteCommit } }, eds),
      ),
    [onRouteCommit, setEdges],
  )

  const onNodeClick = useCallback(
    (_: MouseEvent, node: GraphFlowNode) => {
      onSelectNode?.(node)
    },
    [onSelectNode],
  )

  const onNodeDragStop = useCallback<OnNodeDrag<GraphFlowNode>>(
    (_, node) => {
      const nodeType = node.data.nodeType
      if (nodeType !== 'context' && nodeType !== 'agent') return
      void fetch(`${apiBase}/v1/graph/positions`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          positions: [
            {
              node_type: nodeType,
              node_id: node.id,
              x: node.position.x,
              y: node.position.y,
            },
          ],
        }),
      }).then((res) => {
        if (!res.ok) return
        queryClient.setQueryData<GraphApiResponse>(['graph'], (current) => {
          if (!current) return current
          return {
            ...current,
            nodes: current.nodes.map((item) =>
              item.id === node.id ? { ...item, x: node.position.x, y: node.position.y } : item,
            ),
          }
        })
      })
    },
    [queryClient],
  )

  const onBoundaryDragStart = useCallback(() => {
    boundaryDragRef.current = {
      nodes,
      edges,
      laneExtra,
    }
  }, [edges, laneExtra, nodes])

  const onBoundaryDrag = useCallback(
    (ctx: LaneBoundaryDragContext, deltaY: number) => {
      const snapshot = boundaryDragRef.current
      if (!snapshot) return
      const result = computeBoundaryDrag(snapshot, ctx, deltaY)
      setNodes(result.nodes)
      setEdges(result.edges)
      setLaneExtra(result.laneExtra)
    },
    [setEdges, setNodes],
  )

  const onBoundaryDragEnd = useCallback(
    (ctx: LaneBoundaryDragContext, deltaY: number) => {
      const snapshot = boundaryDragRef.current
      boundaryDragRef.current = null
      if (!snapshot) return

      const result = computeBoundaryDrag(snapshot, ctx, deltaY)
      setNodes(result.nodes)
      setEdges(result.edges)
      setLaneExtra(result.laneExtra)
      saveLaneExtra(result.laneExtra)

      if (result.appliedDy === 0 || result.shiftedNodeIds.size === 0) return

      const positions = result.nodes.flatMap((node) => {
        if (!result.shiftedNodeIds.has(node.id)) return []
        const nodeType = node.data.nodeType
        if (nodeType !== 'context' && nodeType !== 'agent') return []
        return [{ node_type: nodeType, node_id: node.id, x: node.position.x, y: node.position.y }]
      })
      const routes = result.edges.flatMap((edge) => {
        if (!result.shiftedEdgePairs.has(`${edge.source}:${edge.target}`)) return []
        return [{ source: edge.source, target: edge.target, points: edge.data?.points ?? [] }]
      })

      void Promise.all([
        positions.length
          ? fetch(`${apiBase}/v1/graph/positions`, {
              method: 'PUT',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ positions }),
            })
          : Promise.resolve(null),
        routes.length
          ? fetch(`${apiBase}/v1/graph/routes`, {
              method: 'PUT',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ routes }),
            })
          : Promise.resolve(null),
      ])
        .then(([positionsRes, routesRes]) => {
          if ((positionsRes && !positionsRes.ok) || (routesRes && !routesRes.ok)) {
            toast.error('Lane resized, but saving positions failed')
            return
          }
          queryClient.setQueryData<GraphApiResponse>(['graph'], (current) => {
            if (!current) return current
            const byId = new Map(
              result.nodes
                .filter((node) => result.shiftedNodeIds.has(node.id))
                .map((node) => [node.id, node.position]),
            )
            const byPair = new Map(
              result.edges
                .filter((edge) => result.shiftedEdgePairs.has(`${edge.source}:${edge.target}`))
                .map((edge) => [`${edge.source}:${edge.target}`, edge.data?.points ?? []]),
            )
            return {
              nodes: current.nodes.map((node) => {
                const pos = byId.get(node.id)
                return pos ? { ...node, x: pos.x, y: pos.y } : node
              }),
              edges: current.edges.map((edge) => {
                const pts = byPair.get(`${edge.source}:${edge.target}`)
                return pts ? { ...edge, points: pts } : edge
              }),
            }
          })
        })
        .catch(() => {
          toast.error('Lane resized, but saving positions failed')
        })
    },
    [queryClient, setEdges, setNodes],
  )

  const onGraphInvalidate = useCallback(async () => {
    await queryClient.invalidateQueries({ queryKey: ['graph'] })
  }, [queryClient])

  const onFengShui = useCallback(async () => {
    if (layingOut || nodes.length === 0) return
    setLayingOut(true)
    try {
      const measured = new Map(getNodes().map((node) => [node.id, node]))
      const sourceNodes = nodes.map((node) => {
        const live = measured.get(node.id)
        return live ? { ...node, measured: live.measured, width: live.width, height: live.height } : node
      })
      const laidOut = await layoutGraph(sourceNodes, edges)
      setNodes(laidOut.nodes)
      setEdges(laidOut.edges)
      setLaneExtra({})
      saveLaneExtra({})

      const positions = laidOut.nodes.flatMap((node) => {
        const nodeType = node.data.nodeType
        if (nodeType !== 'context' && nodeType !== 'agent') return []
        return [{ node_type: nodeType, node_id: node.id, x: node.position.x, y: node.position.y }]
      })
      const routes = laidOut.edges.map((edge) => ({
        source: edge.source,
        target: edge.target,
        points: edge.data?.points ?? [],
      }))

      const [positionsRes, routesRes] = await Promise.all([
        positions.length
          ? fetch(`${apiBase}/v1/graph/positions`, {
              method: 'PUT',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ positions }),
            })
          : Promise.resolve(null),
        routes.length
          ? fetch(`${apiBase}/v1/graph/routes`, {
              method: 'PUT',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ routes }),
            })
          : Promise.resolve(null),
      ])
      if ((positionsRes && !positionsRes.ok) || (routesRes && !routesRes.ok)) {
        toast.error('Layout applied, but saving it failed')
      } else {
        queryClient.setQueryData<GraphApiResponse>(['graph'], (current) => {
          if (!current) return current
          const byId = new Map(laidOut.nodes.map((node) => [node.id, node.position]))
          const byPair = new Map(
            laidOut.edges.map((edge) => [`${edge.source}:${edge.target}`, edge.data?.points ?? []]),
          )
          return {
            nodes: current.nodes.map((node) => {
              const position = byId.get(node.id)
              return position ? { ...node, x: position.x, y: position.y } : node
            }),
            edges: current.edges.map((edge) => ({
              ...edge,
              points: byPair.get(`${edge.source}:${edge.target}`) ?? edge.points,
            })),
          }
        })
      }
      requestAnimationFrame(() => {
        void fitView({ padding: 0.16, duration: 240 })
      })
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Could not arrange the graph')
    } finally {
      setLayingOut(false)
    }
  }, [edges, fitView, getNodes, layingOut, nodes, queryClient, setEdges, setNodes])

  const defaultEdgeOptions = useMemo(
    () => ({
      style: { stroke: 'var(--muted-foreground)', strokeWidth: 2 },
      markerEnd: {
        type: MarkerType.ArrowClosed,
        color: 'var(--muted-foreground)',
        width: 16,
        height: 16,
      },
    }),
    [],
  )

  // Fan each node's connectors out along its side instead of stacking them on
  // the single handle: group edges by shared source and by shared target,
  // order each group by the opposite end's height to reduce crossings, and
  // hand every edge its slot so the renderer can offset the attach point.
  const edgesWithSlots = useMemo(() => {
    const centerY = new Map<string, number>()
    for (const node of nodes) {
      const height = node.measured?.height ?? node.height ?? 88
      centerY.set(node.id, node.position.y + height / 2)
    }
    const bySource = new Map<string, RoutedStepFlowEdge[]>()
    const byTarget = new Map<string, RoutedStepFlowEdge[]>()
    for (const edge of edges) {
      ;(bySource.get(edge.source) ?? bySource.set(edge.source, []).get(edge.source)!).push(edge)
      ;(byTarget.get(edge.target) ?? byTarget.set(edge.target, []).get(edge.target)!).push(edge)
    }
    const slots = new Map<string, { sourceSlot?: EdgeSlot; targetSlot?: EdgeSlot }>()
    for (const group of bySource.values()) {
      group.sort((a, b) => (centerY.get(a.target) ?? 0) - (centerY.get(b.target) ?? 0))
      group.forEach((edge, index) => {
        const entry = slots.get(edge.id) ?? {}
        entry.sourceSlot = { slot: index, count: group.length }
        slots.set(edge.id, entry)
      })
    }
    for (const group of byTarget.values()) {
      group.sort((a, b) => (centerY.get(a.source) ?? 0) - (centerY.get(b.source) ?? 0))
      group.forEach((edge, index) => {
        const entry = slots.get(edge.id) ?? {}
        entry.targetSlot = { slot: index, count: group.length }
        slots.set(edge.id, entry)
      })
    }
    return edges.map((edge) => {
      const entry = slots.get(edge.id)
      if (!entry) return edge
      return { ...edge, data: { ...edge.data, ...entry } }
    })
  }, [edges, nodes])

  const displayEdges = useMemo(() => {
    if (!hoveredNodeId) return edgesWithSlots
    return edgesWithSlots.map((edge) => {
      const highlighted = edge.source === hoveredNodeId || edge.target === hoveredNodeId
      if (!highlighted) return edge
      return { ...edge, data: { ...edge.data, highlighted: true } }
    })
  }, [edgesWithSlots, hoveredNodeId])

  if (graphQuery.isLoading) {
    return <p className="p-4 text-sm text-muted-foreground">Loading graph…</p>
  }

  if (graphQuery.isError) {
    return (
      <p className="p-4 text-sm text-destructive">
        {graphQuery.error instanceof Error ? graphQuery.error.message : 'Could not load graph'}
      </p>
    )
  }

  if (!graphQuery.data?.nodes.length) {
    return <p className="p-4 text-sm text-muted-foreground">No graph nodes yet.</p>
  }

  return (
    <>
    <ReactFlow
      nodes={nodes}
      edges={displayEdges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      onNodeClick={onNodeClick}
      onPaneClick={closePaneMenu}
      onPaneContextMenu={onMapContextMenu}
      onNodeContextMenu={onMapContextMenu}
      onNodeMouseEnter={(_, node) => setHoveredNodeId(node.id)}
      onNodeMouseLeave={() => setHoveredNodeId(null)}
      onNodeDragStop={onNodeDragStop}
      defaultEdgeOptions={defaultEdgeOptions}
      snapToGrid
      snapGrid={[20, 20]}
      fitView
      minZoom={0.05}
      proOptions={{ hideAttribution: true }}
      className="bg-canvas"
    >
      <DepartmentLanes
        nodes={nodes}
        laneExtra={laneExtra}
        onBoundaryDragStart={onBoundaryDragStart}
        onBoundaryDrag={onBoundaryDrag}
        onBoundaryDragEnd={onBoundaryDragEnd}
      />
      <Panel position="top-right" className="mt-3 mr-3">
        <p className="rounded-md border border-border bg-card px-3 py-1.5 text-sm text-muted-foreground shadow-sm">
          right click for options
        </p>
      </Panel>
      <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="var(--canvas-grid)" />
      <Controls className="!rounded-md !border !border-border !bg-card !shadow-sm" showInteractive={false} />
      <MiniMap
        pannable
        zoomable
        className="!rounded-md !border !border-border !bg-card"
        maskColor="color-mix(in oklch, var(--background) 70%, transparent)"
        nodeColor="var(--muted-foreground)"
      />
    </ReactFlow>
    {paneMenu ? (
      <>
        <div
          className="fixed inset-0 z-50"
          aria-hidden
          onClick={closePaneMenu}
          onContextMenu={(event) => {
            event.preventDefault()
            closePaneMenu()
          }}
        />
        <div
          role="menu"
          className="fixed z-50 min-w-40 rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-md"
          style={{ left: paneMenu.clientX, top: paneMenu.clientY }}
        >
          <button
            type="button"
            role="menuitem"
            className="relative flex w-full cursor-default items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-hidden select-none hover:bg-accent hover:text-accent-foreground"
            onClick={() => {
              setNewNodePosition({ x: paneMenu.flowX, y: paneMenu.flowY })
              setNewNodeOpen(true)
              closePaneMenu()
            }}
          >
            <PlusIcon className="size-4" />
            New node
          </button>
          <button
            type="button"
            role="menuitem"
            disabled={layingOut || nodes.length === 0}
            className="relative flex w-full cursor-default items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-hidden select-none hover:bg-accent hover:text-accent-foreground disabled:pointer-events-none disabled:opacity-50"
            onClick={() => {
              setConfirmOpen(true)
              closePaneMenu()
            }}
          >
            <BroomSparklesIcon className="size-4" />
            {layingOut ? 'Arranging…' : 'Tidy Up Layout'}
          </button>
        </div>
      </>
    ) : null}
    <NewNodeDialog
      open={newNodeOpen}
      onOpenChange={(open) => {
        setNewNodeOpen(open)
        if (!open) setNewNodePosition(null)
      }}
      onCreated={onGraphInvalidate}
      initialPosition={newNodePosition}
    />
    <Dialog open={confirmOpen} onOpenChange={setConfirmOpen}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Auto-arrange the graph?</DialogTitle>
          <DialogDescription>
            This repositions every node into department lanes and resets connector routes, replacing the current layout.
            It can&rsquo;t be undone.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => setConfirmOpen(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            onClick={() => {
              setConfirmOpen(false)
              void onFengShui()
            }}
          >
            Arrange
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    </>
  )
}

export function OrgGraph(props: OrgGraphProps) {
  return (
    <ReactFlowProvider>
      <OrgGraphCanvas {...props} />
    </ReactFlowProvider>
  )
}
