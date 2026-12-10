import { useCallback, useEffect, useMemo, useState, type MouseEvent } from 'react'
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
import { BroomSparklesIcon } from 'lucide-react'
import { toast } from 'sonner'
import '@xyflow/react/dist/style.css'

import { GraphNodeCard, type GraphFlowNode } from '@/components/graph/graph-node'
import { layoutGraph } from '@/components/graph/layout-graph'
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
import type { NodeKind, RunStatus } from '@/lib/graph-types'

const nodeTypes = { graphNode: GraphNodeCard }
const edgeTypes = { routedStep: RoutedStepEdge }
const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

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
  status?: RunStatus
  schema_ref?: string | null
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
      status: node.status,
      schemaRef: node.schema_ref ?? undefined,
      nodeType: node.node_type,
      slug: node.slug,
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

/**
 * Starter org graph loaded from the tenant database.
 * Custom node type, token colors, left→right DAG flow, Background/Controls/MiniMap chrome.
 */
function OrgGraphCanvas({ onSelectNode }: OrgGraphProps) {
  const queryClient = useQueryClient()
  const graphQuery = useQuery({ queryKey: ['graph'], queryFn: loadGraph })
  const [nodes, setNodes, onNodesChange] = useNodesState<GraphFlowNode>([])
  const [edges, setEdges, onEdgesChange] = useEdgesState<RoutedStepFlowEdge>([])
  const [layingOut, setLayingOut] = useState(false)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const { fitView, getNodes } = useReactFlow<GraphFlowNode>()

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
      edges={edgesWithSlots}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      onNodeClick={onNodeClick}
      onNodeDragStop={onNodeDragStop}
      defaultEdgeOptions={defaultEdgeOptions}
      snapToGrid
      snapGrid={[20, 20]}
      fitView
      minZoom={0.05}
      proOptions={{ hideAttribution: true }}
      className="bg-canvas"
    >
      <Panel position="top-right" className="mt-3 mr-3">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          disabled={layingOut}
          onClick={() => setConfirmOpen(true)}
        >
          <BroomSparklesIcon />
          {layingOut ? 'Arranging…' : 'Feng shui'}
        </Button>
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
    <Dialog open={confirmOpen} onOpenChange={setConfirmOpen}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Auto-arrange the graph?</DialogTitle>
          <DialogDescription>
            This repositions every node and reroutes its connectors, replacing the current layout.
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
