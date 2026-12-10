import { useCallback, useEffect, useMemo, type MouseEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  addEdge,
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  useEdgesState,
  useNodesState,
  type Connection,
  type OnNodeDrag,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'

import { GraphNodeCard, type GraphFlowNode } from '@/components/graph/graph-node'
import {
  RoutedStepEdge,
  type RoutePoint,
  type RoutedStepEdge as RoutedStepFlowEdge,
} from '@/components/graph/routed-step-edge'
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
export function OrgGraph({ onSelectNode }: OrgGraphProps) {
  const queryClient = useQueryClient()
  const graphQuery = useQuery({ queryKey: ['graph'], queryFn: loadGraph })
  const [nodes, setNodes, onNodesChange] = useNodesState<GraphFlowNode>([])
  const [edges, setEdges, onEdgesChange] = useEdgesState<RoutedStepFlowEdge>([])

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

  const defaultEdgeOptions = useMemo(
    () => ({ style: { stroke: 'var(--muted-foreground)', strokeWidth: 2 } }),
    [],
  )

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
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      onNodeClick={onNodeClick}
      onNodeDragStop={onNodeDragStop}
      defaultEdgeOptions={defaultEdgeOptions}
      fitView
      proOptions={{ hideAttribution: true }}
      className="bg-canvas"
    >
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
  )
}
