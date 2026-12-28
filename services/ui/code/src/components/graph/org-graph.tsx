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
import { BroomSparklesIcon, ChevronDownIcon, EyeIcon, PlusIcon } from 'lucide-react'
import { toast } from 'sonner'
import '@xyflow/react/dist/style.css'

import {
  computeDepartmentLanes,
  DepartmentLanes,
  laneDepartmentKey,
  type DepartmentLane,
  type LaneBoundaryDragContext,
  type LaneExtra,
} from '@/components/graph/department-lanes'
import type { SelectedGraphNode } from '@/components/graph/node-drawer'
import {
  NodeWizardDialog,
  type ExistingGraphNode,
} from '@/components/graph/node-wizard-dialog'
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
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  GRAPH_DISPLAY_MODE_HINT,
  GRAPH_DISPLAY_MODE_LABEL,
  GRAPH_DISPLAY_MODE_SHORT_LABEL,
  resolveStatusHighlightState,
  type CollectionMode,
  type GraphDisplayMode,
  type NodeKind,
  type PermissionLevel,
  type RunStatus,
} from '@/lib/graph-types'
import { useAuth } from '@/lib/auth'

const nodeTypes = { graphNode: GraphNodeCard }
const edgeTypes = { routedStep: RoutedStepEdge }
const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

const NEAREST_LANE_MAX_DISTANCE = 120

function normalizeLaneDepartment(laneId: string): string | undefined {
  if (laneId === 'unassigned') return 'engineering'
  return laneId
}

function departmentForFlowY(flowY: number, lanes: DepartmentLane[]): string | undefined {
  if (lanes.length === 0) return undefined

  const containing = lanes.find((lane) => flowY >= lane.y && flowY <= lane.y + lane.height)
  if (containing) return normalizeLaneDepartment(containing.id)

  let nearest: DepartmentLane | null = null
  let nearestDistance = Infinity
  for (const lane of lanes) {
    const distance =
      flowY < lane.y
        ? lane.y - flowY
        : flowY > lane.y + lane.height
          ? flowY - (lane.y + lane.height)
          : 0
    if (distance < nearestDistance) {
      nearestDistance = distance
      nearest = lane
    }
  }
  if (nearest && nearestDistance <= NEAREST_LANE_MAX_DISTANCE) {
    return normalizeLaneDepartment(nearest.id)
  }
  return 'engineering'
}

function flowNodeType(node: GraphFlowNode): 'agent' | 'context' {
  if (node.data.nodeType === 'agent' || node.data.nodeType === 'context') {
    return node.data.nodeType
  }
  if (
    node.data.kind === 'document' ||
    node.data.kind === 'guidance' ||
    node.data.kind === 'collection'
  ) {
    return 'context'
  }
  return 'agent'
}

export type OrgGraphProps = {
  onSelectNode?: (node: GraphFlowNode) => void
  onNodeCreated?: (node: SelectedGraphNode) => void
  focusNodeRequest?: { id: string; nonce: number } | null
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
  path?: string
  connector_type?: string | null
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

let seedDogfoodPromise: Promise<void> | null = null

async function ensureDogfoodSeeded(): Promise<void> {
  if (seedDogfoodPromise) {
    await seedDogfoodPromise
    return
  }
  seedDogfoodPromise = fetch(`${apiBase}/v1/seed/dogfood`, { method: 'POST' }).then((res) => {
    if (!res.ok) {
      throw new Error(`Seed failed: HTTP ${res.status}`)
    }
  })
  try {
    await seedDogfoodPromise
  } catch (error) {
    seedDogfoodPromise = null
    throw error
  }
}

async function loadGraph(tenantSlug: string): Promise<GraphApiResponse> {
  if (tenantSlug === 'dogfood') {
    await ensureDogfoodSeeded()
  }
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
      path: node.path,
      connectorType: node.connector_type ?? undefined,
      nodeType: node.node_type,
      slug: node.slug,
      isEnabled: node.is_enabled,
      openFlagCount: node.open_flag_count,
      collectionMode: node.collection_mode,
      effectivePermission: node.effective_permission,
    },
  }))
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
const DISPLAY_MODE_STORAGE_KEY = 'aiorg:graph-display-mode'

function loadDisplayMode(): GraphDisplayMode {
  try {
    const raw = window.sessionStorage.getItem(DISPLAY_MODE_STORAGE_KEY)
    if (raw === 'node_type' || raw === 'status') return raw
  } catch {
    // Ignore storage errors (private browsing / quota).
  }
  return 'node_type'
}

function saveDisplayMode(mode: GraphDisplayMode) {
  try {
    window.sessionStorage.setItem(DISPLAY_MODE_STORAGE_KEY, mode)
  } catch {
    // Ignore storage errors (private browsing / quota).
  }
}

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
function OrgGraphCanvas({ onSelectNode, onNodeCreated, focusNodeRequest }: OrgGraphProps) {
  const queryClient = useQueryClient()
  const { activeTenantSlug } = useAuth()
  const [displayMode, setDisplayMode] = useState<GraphDisplayMode>(() => loadDisplayMode())
  const graphQuery = useQuery({
    queryKey: ['graph', activeTenantSlug],
    queryFn: () => loadGraph(activeTenantSlug),
    refetchInterval: displayMode === 'status' ? 2000 : false,
  })
  const [nodes, setNodes, onNodesChange] = useNodesState<GraphFlowNode>([])
  const [edges, setEdges, onEdgesChange] = useEdgesState<RoutedStepFlowEdge>([])
  const [laneExtra, setLaneExtra] = useState<LaneExtra>(() => loadLaneExtra())
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null)
  const [layingOut, setLayingOut] = useState(false)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [newNodeOpen, setNewNodeOpen] = useState(false)
  const [newNodePosition, setNewNodePosition] = useState<{ x: number; y: number } | null>(null)
  const [newNodeDepartment, setNewNodeDepartment] = useState<string | undefined>(undefined)
  const [paneMenu, setPaneMenu] = useState<{
    clientX: number
    clientY: number
    flowX: number
    flowY: number
    department?: string
  } | null>(null)
  const boundaryDragRef = useRef<BoundaryDragSnapshot | null>(null)
  const lastHandledFocusNonceRef = useRef(0)
  const focusTimerRef = useRef<{ rafId: number | null; timerId: number | null }>({
    rafId: null,
    timerId: null,
  })
  const { fitView, getNodes, getZoom, screenToFlowPosition, setCenter } =
    useReactFlow<GraphFlowNode>()

  const closePaneMenu = useCallback(() => setPaneMenu(null), [])

  const onMapContextMenu = useCallback(
    (event: { preventDefault(): void; clientX: number; clientY: number }) => {
      event.preventDefault()
      const flow = screenToFlowPosition({ x: event.clientX, y: event.clientY })
      const flowX = Math.round(flow.x / GRID) * GRID
      const flowY = Math.round(flow.y / GRID) * GRID
      const lanes = computeDepartmentLanes(nodes, laneExtra)
      const department = departmentForFlowY(flowY, lanes)
      setPaneMenu({
        clientX: event.clientX,
        clientY: event.clientY,
        flowX,
        flowY,
        department,
      })
    },
    [laneExtra, nodes, screenToFlowPosition],
  )

  const existingNodes = useMemo((): ExistingGraphNode[] => {
    const contextIdsWithWriter = new Set(edges.map((edge) => edge.target))
    return nodes.map((node) => {
      const nodeType = flowNodeType(node)
      return {
        id: node.id,
        nodeType,
        kind: node.data.kind,
        title: node.data.title,
        slug: node.data.slug,
        path: node.data.path,
        department: node.data.department,
        connectorType: node.data.connectorType,
        hasWriter: nodeType === 'context' && contextIdsWithWriter.has(node.id),
      }
    })
  }, [edges, nodes])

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
        queryClient.setQueryData<GraphApiResponse>(['graph', activeTenantSlug], (current) => {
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
    [activeTenantSlug, queryClient],
  )

  useEffect(() => {
    if (!graphQuery.data) return
    setNodes(toFlowNodes(graphQuery.data.nodes))
    setEdges(toFlowEdges(graphQuery.data.edges, onRouteCommit))
  }, [graphQuery.data, onRouteCommit, setEdges, setNodes])

  useEffect(() => {
    const timers = focusTimerRef.current
    return () => {
      if (timers.rafId !== null) window.cancelAnimationFrame(timers.rafId)
      if (timers.timerId !== null) window.clearTimeout(timers.timerId)
    }
  }, [])

  useEffect(() => {
    if (!focusNodeRequest || focusNodeRequest.nonce === lastHandledFocusNonceRef.current) {
      return
    }
    const liveNodes = getNodes()
    const target =
      liveNodes.find((n) => n.id === focusNodeRequest.id) ??
      nodes.find((n) => n.id === focusNodeRequest.id)
    if (!target) return

    lastHandledFocusNonceRef.current = focusNodeRequest.nonce

    if (focusTimerRef.current.rafId !== null) {
      window.cancelAnimationFrame(focusTimerRef.current.rafId)
    }
    if (focusTimerRef.current.timerId !== null) {
      window.clearTimeout(focusTimerRef.current.timerId)
    }

    focusTimerRef.current.rafId = window.requestAnimationFrame(() => {
      focusTimerRef.current.rafId = null
      focusTimerRef.current.timerId = window.setTimeout(() => {
        focusTimerRef.current.timerId = null
        const latest = getNodes().find((n) => n.id === target.id) ?? target
        const width = latest.measured?.width ?? latest.width ?? 224
        const height = latest.measured?.height ?? latest.height ?? 88
        const nodeCenterX = latest.position.x + width / 2
        const nodeCenterY = latest.position.y + height / 2

        const flowEl = document.querySelector<HTMLElement>('.react-flow')
        const drawerEl = document.querySelector<HTMLElement>('[data-testid="node-drawer-content"]')
        let overlapPx = 0
        if (flowEl) {
          const flowRect = flowEl.getBoundingClientRect()
          const drawerWidth = drawerEl?.offsetWidth || Math.min(576, flowRect.width * 0.6)
          overlapPx = Math.max(0, Math.min(drawerWidth, flowRect.width * 0.85))
        }

        const currentZoom = getZoom()
        const targetZoom = Math.min(Math.max(currentZoom, 0.85), 1.2)
        const targetX = nodeCenterX + overlapPx / (2 * targetZoom)

        setNodes((curr) =>
          curr.map((n) =>
            n.selected === (n.id === target.id) ? n : { ...n, selected: n.id === target.id },
          ),
        )
        void setCenter(targetX, nodeCenterY, { zoom: targetZoom, duration: 300 })
      }, 60)
    })
  }, [focusNodeRequest, getNodes, getZoom, nodes, setCenter, setNodes])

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
        queryClient.setQueryData<GraphApiResponse>(['graph', activeTenantSlug], (current) => {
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
    [activeTenantSlug, queryClient],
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
          queryClient.setQueryData<GraphApiResponse>(['graph', activeTenantSlug], (current) => {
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
    [activeTenantSlug, queryClient, setEdges, setNodes],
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
        queryClient.setQueryData<GraphApiResponse>(['graph', activeTenantSlug], (current) => {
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
  }, [activeTenantSlug, edges, fitView, getNodes, layingOut, nodes, queryClient, setEdges, setNodes])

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

  const displayNodes = useMemo(
    () => nodes.map((node) => ({ ...node, data: { ...node.data, displayMode } })),
    [displayMode, nodes],
  )

  const displayEdges = useMemo(() => {
    if (displayMode === 'node_type') {
      if (!hoveredNodeId) return edgesWithSlots
      return edgesWithSlots.map((edge) => {
        const highlighted = edge.source === hoveredNodeId || edge.target === hoveredNodeId
        if (!highlighted) return edge
        return { ...edge, data: { ...edge.data, highlighted: true } }
      })
    }

    const nodeById = new Map(nodes.map((node) => [node.id, node]))
    return edgesWithSlots.map((edge) => {
      const highlighted =
        hoveredNodeId != null && (edge.source === hoveredNodeId || edge.target === hoveredNodeId)
      const sourceNode = nodeById.get(edge.source)
      const sourceState = sourceNode ? resolveStatusHighlightState(sourceNode.data) : 'neutral'

      switch (sourceState) {
        case 'active':
          return {
            ...edge,
            animated: true,
            style: { stroke: 'var(--status-running)', strokeWidth: 2.5 },
            data: {
              ...edge.data,
              highlighted: highlighted || undefined,
              markerColor: 'var(--status-running)',
            },
          }
        case 'on':
          return {
            ...edge,
            animated: false,
            style: { stroke: 'var(--status-succeeded)', strokeWidth: 2 },
            data: {
              ...edge.data,
              highlighted: highlighted || undefined,
              markerColor: 'var(--status-succeeded)',
            },
          }
        case 'off':
          return {
            ...edge,
            animated: false,
            style: { stroke: 'var(--status-off)', strokeWidth: 1.75, opacity: 0.45 },
            data: {
              ...edge.data,
              highlighted: highlighted || undefined,
              markerColor: 'var(--status-off)',
            },
          }
        default:
          return {
            ...edge,
            animated: false,
            style: { stroke: 'var(--muted-foreground)', strokeWidth: 1.75 },
            data: {
              ...edge.data,
              highlighted: highlighted || undefined,
              markerColor: undefined,
            },
          }
      }
    })
  }, [displayMode, edgesWithSlots, hoveredNodeId, nodes])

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
      nodes={displayNodes}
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
      <Panel position="top-left" className="mt-3 ml-3">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-label="Display Mode"
              data-display-mode={displayMode}
              className="h-8 gap-1.5 bg-card/95 px-2.5 text-xs font-medium shadow-sm backdrop-blur-xs hover:bg-accent"
            >
              <EyeIcon className="size-3.5 text-muted-foreground" />
              <span className="text-muted-foreground">Display:</span>
              <span>{GRAPH_DISPLAY_MODE_SHORT_LABEL[displayMode]}</span>
              <ChevronDownIcon className="size-3.5 text-muted-foreground" />
            </Button>
          </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="min-w-64">
          <DropdownMenuLabel className="text-xs font-medium text-muted-foreground">
            Display Mode
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          <DropdownMenuRadioGroup
            value={displayMode}
            onValueChange={(value) => {
              if (value !== 'node_type' && value !== 'status') return
              setDisplayMode(value)
              saveDisplayMode(value)
            }}
          >
            {(Object.keys(GRAPH_DISPLAY_MODE_LABEL) as GraphDisplayMode[]).map((mode) => (
              <DropdownMenuRadioItem key={mode} value={mode} className="justify-between gap-4">
                <span className="whitespace-nowrap">{GRAPH_DISPLAY_MODE_LABEL[mode]}</span>
                <span className="whitespace-nowrap text-xs text-muted-foreground">
                  {GRAPH_DISPLAY_MODE_HINT[mode]}
                </span>
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
        </DropdownMenuContent>
        </DropdownMenu>
      </Panel>
      <Panel position="top-right" className="pointer-events-none mt-3 mr-3 select-none">
        <p className="text-xs text-muted-foreground">Right-click for options</p>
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
              setNewNodeDepartment(paneMenu.department)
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
    <NodeWizardDialog
      open={newNodeOpen}
      onOpenChange={(open) => {
        setNewNodeOpen(open)
        if (!open) {
          setNewNodePosition(null)
          setNewNodeDepartment(undefined)
        }
      }}
      initialPosition={newNodePosition}
      initialDepartment={newNodeDepartment}
      existingNodes={existingNodes}
      onCreated={async (selected) => {
        await onGraphInvalidate()
        onNodeCreated?.(selected)
      }}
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
