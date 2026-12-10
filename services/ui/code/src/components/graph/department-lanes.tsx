import { useMemo, useState } from 'react'
import { useReactFlow, useViewport, ViewportPortal } from '@xyflow/react'

import type { GraphFlowNode } from '@/components/graph/graph-node'
import { departmentLabel, sortDepartments } from '@/lib/graph-types'
import { cn } from '@/lib/utils'

export type LaneExtra = Record<string, { top?: number; bottom?: number }>

export type LaneBoundaryEdge = 'top' | 'bottom'

export type DepartmentLane = {
  id: string
  label: string
  nodeCount: number
  x: number
  y: number
  width: number
  height: number
  contentTop: number
  contentBottom: number
}

export type LaneBoundaryDragContext = {
  laneId: string
  laneIndex: number
  edge: LaneBoundaryEdge
  lanes: DepartmentLane[]
}

const DEFAULT_NODE_WIDTH = 224
const DEFAULT_NODE_HEIGHT = 136
const LANE_PAD_Y = 32
const MIN_LANE_HEIGHT = 180
const MIN_LANE_SEPARATION = 24

function nodeWidth(node: GraphFlowNode): number {
  return node.measured?.width ?? node.width ?? DEFAULT_NODE_WIDTH
}

function nodeHeight(node: GraphFlowNode): number {
  return node.measured?.height ?? node.height ?? DEFAULT_NODE_HEIGHT
}

export function laneDepartmentKey(node: GraphFlowNode): string {
  return (node.data.department || 'unassigned').trim().toLowerCase() || 'unassigned'
}

export function computeDepartmentLanes(
  nodes: GraphFlowNode[],
  laneExtra?: LaneExtra,
): DepartmentLane[] {
  if (nodes.length === 0) {
    return []
  }

  const groups = new Map<string, GraphFlowNode[]>()
  for (const node of nodes) {
    const key = laneDepartmentKey(node)
    const bucket = groups.get(key)
    if (bucket) {
      bucket.push(node)
    } else {
      groups.set(key, [node])
    }
  }

  let minNodeX = Infinity
  let maxNodeRight = -Infinity
  for (const node of nodes) {
    const x = node.position.x
    const right = x + nodeWidth(node)
    if (x < minNodeX) {
      minNodeX = x
    }
    if (right > maxNodeRight) {
      maxNodeRight = right
    }
  }

  const laneX = minNodeX - 180
  const laneWidth = Math.max(600, maxNodeRight + 40 - laneX)

  const lanes = sortDepartments(groups.keys()).map((id) => {
    const groupNodes = groups.get(id) ?? []
    let minY = Infinity
    let maxBottom = -Infinity
    for (const node of groupNodes) {
      const y = node.position.y
      const bottom = y + nodeHeight(node)
      if (y < minY) {
        minY = y
      }
      if (bottom > maxBottom) {
        maxBottom = bottom
      }
    }

    const contentTop = minY - LANE_PAD_Y
    const contentBottom = Math.max(contentTop + MIN_LANE_HEIGHT, maxBottom + LANE_PAD_Y)
    const extraTop = Math.max(0, laneExtra?.[id]?.top ?? 0)
    const extraBottom = Math.max(0, laneExtra?.[id]?.bottom ?? 0)
    const y = contentTop - extraTop
    const bottom = contentBottom + extraBottom

    return {
      id,
      label: departmentLabel(id === 'unassigned' ? undefined : id),
      nodeCount: groupNodes.length,
      x: laneX,
      y,
      width: laneWidth,
      height: bottom - y,
      contentTop,
      contentBottom,
    }
  })

  // Trim extra margin (never content bounds) so expanded margins cannot overlap an adjacent lane.
  for (let i = 0; i < lanes.length - 1; i += 1) {
    const upper = lanes[i]
    const lower = lanes[i + 1]
    const upperBottom = upper.y + upper.height
    const overlap = upperBottom + MIN_LANE_SEPARATION - lower.y
    if (overlap <= 0) continue

    const upperSlack = Math.max(0, upperBottom - upper.contentBottom)
    const trimUpper = Math.min(upperSlack, overlap)
    if (trimUpper > 0) {
      upper.height -= trimUpper
    }

    const remaining = overlap - trimUpper
    if (remaining > 0) {
      const lowerSlack = Math.max(0, lower.contentTop - lower.y)
      const trimLower = Math.min(lowerSlack, remaining)
      if (trimLower > 0) {
        lower.y += trimLower
        lower.height -= trimLower
      }
    }
  }

  return lanes
}

export function DepartmentLanes({
  nodes,
  laneExtra,
  onBoundaryDragStart,
  onBoundaryDrag,
  onBoundaryDragEnd,
}: {
  nodes: GraphFlowNode[]
  laneExtra?: LaneExtra
  onBoundaryDragStart?: (ctx: LaneBoundaryDragContext) => void
  onBoundaryDrag?: (ctx: LaneBoundaryDragContext, deltaY: number) => void
  onBoundaryDragEnd?: (ctx: LaneBoundaryDragContext, deltaY: number) => void
}) {
  const { screenToFlowPosition } = useReactFlow()
  const { zoom } = useViewport()
  const lanes = useMemo(() => computeDepartmentLanes(nodes, laneExtra), [nodes, laneExtra])
  const [activeHandle, setActiveHandle] = useState<string | null>(null)

  if (lanes.length === 0) {
    return null
  }

  const safeZoom = Math.max(zoom, 0.05)
  const hitHeight = Math.min(48, Math.max(16, 14 / safeZoom))
  const barHeight = Math.min(16, Math.max(2, 2 / safeZoom))

  const startResize = (
    event: React.PointerEvent<HTMLDivElement>,
    lane: DepartmentLane,
    laneIndex: number,
    edge: LaneBoundaryEdge,
  ) => {
    if (event.button !== 0) return
    event.stopPropagation()
    event.preventDefault()

    const handleKey = `${lane.id}:${edge}`
    const startFlowY = screenToFlowPosition({ x: event.clientX, y: event.clientY }).y
    const ctx: LaneBoundaryDragContext = {
      laneId: lane.id,
      laneIndex,
      edge,
      lanes: lanes.map((item) => ({ ...item })),
    }

    setActiveHandle(handleKey)
    onBoundaryDragStart?.(ctx)

    let lastDeltaY = 0
    const onMove = (moveEvent: PointerEvent) => {
      const currentFlowY = screenToFlowPosition({ x: moveEvent.clientX, y: moveEvent.clientY }).y
      lastDeltaY = currentFlowY - startFlowY
      onBoundaryDrag?.(ctx, lastDeltaY)
    }
    const onUp = (upEvent: PointerEvent) => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      const currentFlowY = screenToFlowPosition({ x: upEvent.clientX, y: upEvent.clientY }).y
      lastDeltaY = currentFlowY - startFlowY
      setActiveHandle(null)
      onBoundaryDragEnd?.(ctx, lastDeltaY)
    }

    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }

  return (
    <ViewportPortal>
      {lanes.map((lane, index) => {
        const topKey = `${lane.id}:top`
        const bottomKey = `${lane.id}:bottom`
        const topActive = activeHandle === topKey
        const bottomActive = activeHandle === bottomKey

        return (
          <div
            key={lane.id}
            data-lane-id={lane.id}
            className={cn(
              'absolute rounded-xl border border-lane-border',
              index % 2 === 0 ? 'bg-lane-band-a' : 'bg-lane-band-b',
            )}
            style={{
              left: lane.x,
              top: lane.y,
              width: lane.width,
              height: lane.height,
            }}
          >
            <div
              role="separator"
              aria-orientation="horizontal"
              aria-label={`Resize top boundary of ${lane.label} lane`}
              data-lane-handle={`${lane.id}:top`}
              className="nodrag nopan group pointer-events-auto absolute inset-x-0 flex cursor-ns-resize items-center"
              style={{ top: -hitHeight / 2, height: hitHeight }}
              onPointerDown={(event) => startResize(event, lane, index, 'top')}
            >
              <div
                className={cn(
                  'w-full rounded-full transition-colors',
                  topActive ? 'bg-primary' : 'bg-transparent group-hover:bg-primary/70',
                )}
                style={{ height: barHeight }}
              />
            </div>

            <div className="w-40 px-4 py-4">
              <p className="text-lg font-semibold tracking-tight text-foreground/80">{lane.label}</p>
              <p className="text-xs text-muted-foreground">
                {lane.nodeCount} {lane.nodeCount === 1 ? 'node' : 'nodes'}
              </p>
            </div>

            <div
              role="separator"
              aria-orientation="horizontal"
              aria-label={`Resize bottom boundary of ${lane.label} lane`}
              data-lane-handle={`${lane.id}:bottom`}
              className="nodrag nopan group pointer-events-auto absolute inset-x-0 flex cursor-ns-resize items-center"
              style={{ bottom: -hitHeight / 2, height: hitHeight }}
              onPointerDown={(event) => startResize(event, lane, index, 'bottom')}
            >
              <div
                className={cn(
                  'w-full rounded-full transition-colors',
                  bottomActive ? 'bg-primary' : 'bg-transparent group-hover:bg-primary/70',
                )}
                style={{ height: barHeight }}
              />
            </div>
          </div>
        )
      })}
    </ViewportPortal>
  )
}
