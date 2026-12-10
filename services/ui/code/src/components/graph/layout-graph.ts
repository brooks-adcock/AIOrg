import ELK from 'elkjs/lib/elk.bundled.js'
import type { ElkExtendedEdge, ElkNode } from 'elkjs/lib/elk-api'

import type { GraphFlowNode } from '@/components/graph/graph-node'
import type { RoutePoint, RoutedStepEdge } from '@/components/graph/routed-step-edge'

const elk = new ELK()

const FALLBACK_WIDTH = 224
const FALLBACK_HEIGHT = 88
const MAX_ROUTE_POINTS = 80

export type LaidOutGraph = {
  nodes: GraphFlowNode[]
  edges: RoutedStepEdge[]
}

function nodeSize(node: GraphFlowNode) {
  return {
    width: node.measured?.width ?? node.width ?? FALLBACK_WIDTH,
    height: node.measured?.height ?? node.height ?? FALLBACK_HEIGHT,
  }
}

function samePoint(a: RoutePoint, b: RoutePoint) {
  return Math.abs(a.x - b.x) < 0.5 && Math.abs(a.y - b.y) < 0.5
}

function simplify(points: RoutePoint[]): RoutePoint[] {
  const deduped: RoutePoint[] = []
  for (const point of points) {
    const prev = deduped[deduped.length - 1]
    if (prev && samePoint(prev, point)) continue
    deduped.push({ x: point.x, y: point.y })
  }
  const out: RoutePoint[] = []
  for (let i = 0; i < deduped.length; i += 1) {
    if (i === 0 || i === deduped.length - 1) {
      out.push(deduped[i])
      continue
    }
    const prev = out[out.length - 1]
    const curr = deduped[i]
    const next = deduped[i + 1]
    const collinear =
      (Math.abs(prev.x - curr.x) < 0.5 && Math.abs(curr.x - next.x) < 0.5) ||
      (Math.abs(prev.y - curr.y) < 0.5 && Math.abs(curr.y - next.y) < 0.5)
    if (!collinear) out.push(curr)
  }
  return out
}

function routePoints(edge: ElkExtendedEdge | undefined): RoutePoint[] {
  const sections = edge?.sections ?? []
  const raw: RoutePoint[] = []
  for (const section of sections) {
    raw.push(section.startPoint, ...(section.bendPoints ?? []), section.endPoint)
  }
  const path = simplify(raw)
  if (path.length < 3) return []
  let interior = path.slice(1, -1)
  if (interior.length === 1) {
    const bend = interior[0]
    const end = path[path.length - 1]
    interior = [bend, { x: (bend.x + end.x) / 2, y: (bend.y + end.y) / 2 }]
  }
  return interior.slice(0, MAX_ROUTE_POINTS)
}

/**
 * Layered left-to-right layout with orthogonal routes.
 * Positions nodes in columns and returns interior connector points.
 */
export async function layoutGraph(nodes: GraphFlowNode[], edges: RoutedStepEdge[]): Promise<LaidOutGraph> {
  const ids = new Set(nodes.map((node) => node.id))
  const graph: ElkNode = {
    id: 'root',
    layoutOptions: {
      'elk.algorithm': 'layered',
      'elk.direction': 'RIGHT',
      'elk.edgeRouting': 'ORTHOGONAL',
      'elk.spacing.nodeNode': '48',
      'elk.layered.spacing.nodeNodeBetweenLayers': '96',
      'elk.spacing.edgeNode': '20',
      'elk.layered.spacing.edgeNodeBetweenLayers': '24',
      'elk.spacing.edgeEdge': '12',
      'elk.layered.nodePlacement.favorStraightEdges': 'true',
      'elk.padding': '[top=24,left=24,bottom=24,right=24]',
    },
    children: nodes.map((node) => {
      const size = nodeSize(node)
      return {
        id: node.id,
        width: size.width,
        height: size.height,
        layoutOptions: {
          'elk.portConstraints': 'FIXED_SIDE',
        },
        ports: [
          {
            id: `${node.id}__in`,
            width: 8,
            height: 8,
            layoutOptions: { 'elk.port.side': 'WEST' },
          },
          {
            id: `${node.id}__out`,
            width: 8,
            height: 8,
            layoutOptions: { 'elk.port.side': 'EAST' },
          },
        ],
      }
    }),
    edges: edges
      .filter((edge) => ids.has(edge.source) && ids.has(edge.target) && edge.source !== edge.target)
      .map((edge) => ({
        id: edge.id,
        sources: [`${edge.source}__out`],
        targets: [`${edge.target}__in`],
      })),
  }

  const layouted = await elk.layout(graph)
  const placed = new Map((layouted.children ?? []).map((child) => [child.id, child]))
  const routes = new Map((layouted.edges ?? []).map((edge) => [edge.id, edge as ElkExtendedEdge]))

  return {
    nodes: nodes.map((node) => {
      const next = placed.get(node.id)
      if (next?.x == null || next?.y == null) return node
      return { ...node, position: { x: next.x, y: next.y } }
    }),
    edges: edges.map((edge) => ({
      ...edge,
      data: {
        ...edge.data,
        points: routePoints(routes.get(edge.id)),
      },
    })),
  }
}
