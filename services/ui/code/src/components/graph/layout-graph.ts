import ELK from 'elkjs/lib/elk.bundled.js'
import type { ElkNode } from 'elkjs/lib/elk-api'

import type { GraphFlowNode } from '@/components/graph/graph-node'
import type { RoutedStepEdge } from '@/components/graph/routed-step-edge'
import { sortDepartments } from '@/lib/graph-types'

const elk = new ELK()

const FALLBACK_WIDTH = 224
const FALLBACK_HEIGHT = 136

export const GRID = 20
export const LANE_LABEL_GUTTER = 180
export const LANE_PAD_Y = 40
export const ROW_GAP = 40
export const LANE_GAP = 40
export const NODE_H_GAP = 20

const FIRST_LANE_TOP = 40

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

function snapToGrid(value: number): number {
  return Math.round(value / GRID) * GRID
}

function departmentKey(node: GraphFlowNode): string {
  const raw = (node.data.department || 'unassigned').trim().toLowerCase()
  return raw || 'unassigned'
}

function fitsRow(snappedX: number, width: number, intervals: [number, number][]): boolean {
  for (const [a, b] of intervals) {
    if (!(snappedX + width + NODE_H_GAP <= a || snappedX >= b + NODE_H_GAP)) {
      return false
    }
  }
  return true
}

type ElkPlacement = {
  node: GraphFlowNode
  elkY: number
  snappedX: number
  width: number
  height: number
}

type PackedRow = {
  intervals: [number, number][]
  maxHeight: number
  nodes: { node: GraphFlowNode; x: number }[]
}

/**
 * Global ELK columns, then department swimlanes with row packing.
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

  const elkById = new Map<string, ElkPlacement>()
  let minElkX = Number.POSITIVE_INFINITY

  for (const node of nodes) {
    const next = placed.get(node.id)
    if (next?.x == null || next?.y == null || !Number.isFinite(next.x) || !Number.isFinite(next.y)) continue
    minElkX = Math.min(minElkX, next.x)
    const size = nodeSize(node)
    elkById.set(node.id, {
      node,
      elkY: next.y,
      snappedX: 0,
      width: size.width,
      height: size.height,
    })
  }

  if (Number.isFinite(minElkX)) {
    for (const placement of elkById.values()) {
      const raw = placed.get(placement.node.id)!
      placement.snappedX = snapToGrid(raw.x! - minElkX + LANE_LABEL_GUTTER)
    }
  }

  const byDepartment = new Map<string, ElkPlacement[]>()
  for (const placement of elkById.values()) {
    const key = departmentKey(placement.node)
    const list = byDepartment.get(key) ?? []
    list.push(placement)
    byDepartment.set(key, list)
  }

  const departmentOrder = sortDepartments(byDepartment.keys())
  const positions = new Map<string, { x: number; y: number }>()

  let laneTop = snapToGrid(FIRST_LANE_TOP)

  for (const dept of departmentOrder) {
    const deptNodes = byDepartment.get(dept)
    if (!deptNodes?.length) continue

    deptNodes.sort((a, b) => {
      if (a.snappedX !== b.snappedX) return a.snappedX - b.snappedX
      if (a.elkY !== b.elkY) return a.elkY - b.elkY
      return (a.node.data.title ?? '').localeCompare(b.node.data.title ?? '')
    })

    const rows: PackedRow[] = []

    for (const placement of deptNodes) {
      const { node, snappedX, width, height } = placement
      let row = rows.find((r) => fitsRow(snappedX, width, r.intervals))
      if (!row) {
        row = { intervals: [], maxHeight: 0, nodes: [] }
        rows.push(row)
      }
      row.intervals.push([snappedX, snappedX + width])
      row.maxHeight = Math.max(row.maxHeight, height)
      row.nodes.push({ node, x: snappedX })
    }

    let rowY = snapToGrid(laneTop + LANE_PAD_Y)
    let lastRowY = rowY
    let lastRowMaxHeight = 0

    for (const row of rows) {
      lastRowY = rowY
      lastRowMaxHeight = row.maxHeight
      for (const entry of row.nodes) {
        const x = snapToGrid(entry.x)
        const y = snapToGrid(rowY)
        positions.set(entry.node.id, { x, y })
      }
      rowY = snapToGrid(rowY + row.maxHeight + ROW_GAP)
    }

    const laneBottom = snapToGrid(lastRowY + lastRowMaxHeight + LANE_PAD_Y)
    laneTop = snapToGrid(laneBottom + LANE_GAP)
  }

  return {
    nodes: nodes.map((node) => {
      const pos = positions.get(node.id)
      if (!pos) return node
      const x = snapToGrid(pos.x)
      const y = snapToGrid(pos.y)
      if (!Number.isFinite(x) || !Number.isFinite(y)) return node
      return { ...node, position: { x, y } }
    }),
    edges: edges.map((edge) => ({
      ...edge,
      data: {
        ...edge.data,
        points: [],
      },
    })),
  }
}