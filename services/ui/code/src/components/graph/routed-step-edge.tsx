import { useCallback, useRef, useState } from 'react'
import {
  BaseEdge,
  EdgeLabelRenderer,
  useReactFlow,
  type Edge,
  type EdgeProps,
} from '@xyflow/react'
import { RotateCcwIcon } from 'lucide-react'

export type RoutePoint = { x: number; y: number }

/** Where this edge sits among the connectors sharing one side of a node. */
export type EdgeSlot = { slot: number; count: number }

export type RoutedStepEdgeData = {
  points?: RoutePoint[]
  sourceSlot?: EdgeSlot
  targetSlot?: EdgeSlot
  highlighted?: boolean
  markerColor?: string
  onRouteCommit?: (edgeId: string, source: string, target: string, points: RoutePoint[]) => void
}

export type RoutedStepEdge = Edge<RoutedStepEdgeData, 'routedStep'>

const CORNER_RADIUS = 8
const STUB = 16
const SLOT_GAP = 14

/** Vertical offset that fans this edge out from the node's single handle. */
function slotOffset(slot?: EdgeSlot): number {
  if (!slot || slot.count <= 1) return 0
  return (slot.slot - (slot.count - 1) / 2) * SLOT_GAP
}

function isHorizontal(a: RoutePoint, b: RoutePoint) {
  return Math.abs(a.y - b.y) <= Math.abs(a.x - b.x)
}

function simplify(points: RoutePoint[]): RoutePoint[] {
  const deduped: RoutePoint[] = []
  for (const point of points) {
    const prev = deduped[deduped.length - 1]
    if (prev && Math.abs(prev.x - point.x) < 0.5 && Math.abs(prev.y - point.y) < 0.5) continue
    deduped.push(point)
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

function defaultRoute(source: RoutePoint, target: RoutePoint): RoutePoint[] {
  if (target.x > source.x) {
    if (Math.abs(target.y - source.y) < 0.5) return [source, target]
    const midX = (source.x + target.x) / 2
    return [source, { x: midX, y: source.y }, { x: midX, y: target.y }, target]
  }
  const outX = source.x + STUB
  const inX = target.x - STUB
  const midY =
    Math.abs(target.y - source.y) < 0.5 ? source.y + STUB * 2 : (source.y + target.y) / 2
  return [
    source,
    { x: outX, y: source.y },
    { x: outX, y: midY },
    { x: inX, y: midY },
    { x: inX, y: target.y },
    target,
  ]
}

function connect(from: RoutePoint, to: RoutePoint, leaveHorizontal: boolean): RoutePoint[] {
  if (Math.abs(from.x - to.x) < 0.5 || Math.abs(from.y - to.y) < 0.5) return []
  return leaveHorizontal ? [{ x: to.x, y: from.y }] : [{ x: from.x, y: to.y }]
}

function buildPolyline(
  sourceX: number,
  sourceY: number,
  targetX: number,
  targetY: number,
  stored: RoutePoint[],
): RoutePoint[] {
  const source = { x: sourceX, y: sourceY }
  const target = { x: targetX, y: targetY }
  if (!stored.length) return simplify(defaultRoute(source, target))
  const corners =
    stored.length === 1
      ? Math.abs(target.x - source.x) >= Math.abs(target.y - source.y)
        ? [
            { x: stored[0].x, y: source.y },
            { x: stored[0].x, y: target.y },
          ]
        : [
            { x: source.x, y: stored[0].y },
            { x: target.x, y: stored[0].y },
          ]
      : stored
  const first = corners[0]
  const last = corners[corners.length - 1]
  return simplify([
    source,
    ...connect(source, first, true),
    ...corners,
    ...connect(last, target, false),
    target,
  ])
}

function moveSegment(points: RoutePoint[], index: number, pointer: RoutePoint): RoutePoint[] {
  const pts = points.map((point) => ({ ...point }))
  const a = pts[index]
  const b = pts[index + 1]
  if (!a || !b) return pts
  const horizontal = isHorizontal(a, b)
  const source = pts[0]
  const target = pts[pts.length - 1]
  const startFixed = index === 0
  const endFixed = index + 1 === pts.length - 1
  const next: RoutePoint[] = []

  if (horizontal) {
    const y = pointer.y
    if (startFixed) {
      const stubX = source.x + STUB
      next.push(source, { x: stubX, y: source.y }, { x: stubX, y })
    } else {
      next.push(...pts.slice(0, index), { x: a.x, y })
    }
    if (endFixed) {
      const stubX = target.x - STUB
      next.push({ x: stubX, y }, { x: stubX, y: target.y }, target)
    } else {
      next.push({ x: b.x, y }, ...pts.slice(index + 2))
    }
    return simplify(next)
  }

  const x = pointer.x
  if (startFixed) {
    const stubY = source.y + STUB
    next.push(source, { x: source.x, y: stubY }, { x, y: stubY })
  } else {
    next.push(...pts.slice(0, index), { x, y: a.y })
  }
  if (endFixed) {
    const stubY = target.y - STUB
    next.push({ x, y: stubY }, { x: target.x, y: stubY }, target)
  } else {
    next.push({ x, y: b.y }, ...pts.slice(index + 2))
  }
  return simplify(next)
}

function roundedPath(points: RoutePoint[], radius: number): string {
  if (points.length < 2) return ''
  let path = `M ${points[0].x} ${points[0].y}`
  for (let i = 1; i < points.length - 1; i += 1) {
    const prev = points[i - 1]
    const curr = points[i]
    const next = points[i + 1]
    const inDx = curr.x - prev.x
    const inDy = curr.y - prev.y
    const outDx = next.x - curr.x
    const outDy = next.y - curr.y
    const inLen = Math.hypot(inDx, inDy) || 1
    const outLen = Math.hypot(outDx, outDy) || 1
    const r = Math.min(radius, inLen / 2, outLen / 2)
    const start = { x: curr.x - (inDx / inLen) * r, y: curr.y - (inDy / inLen) * r }
    const end = { x: curr.x + (outDx / outLen) * r, y: curr.y + (outDy / outLen) * r }
    path += ` L ${start.x} ${start.y} Q ${curr.x} ${curr.y} ${end.x} ${end.y}`
  }
  const last = points[points.length - 1]
  path += ` L ${last.x} ${last.y}`
  return path
}

/** Point halfway along the polyline, used to anchor the on-line reset control. */
function midpoint(points: RoutePoint[]): RoutePoint {
  if (points.length === 0) return { x: 0, y: 0 }
  if (points.length === 1) return points[0]
  const lengths = points.slice(1).map((point, i) => Math.hypot(point.x - points[i].x, point.y - points[i].y))
  const total = lengths.reduce((sum, len) => sum + len, 0)
  let remaining = total / 2
  for (let i = 0; i < lengths.length; i += 1) {
    if (remaining <= lengths[i]) {
      const t = lengths[i] ? remaining / lengths[i] : 0
      const a = points[i]
      const b = points[i + 1]
      return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t }
    }
    remaining -= lengths[i]
  }
  return points[points.length - 1]
}

export function RoutedStepEdge({
  id,
  source,
  target,
  sourceX,
  sourceY,
  targetX,
  targetY,
  data,
  markerEnd,
  markerStart,
  style,
  interactionWidth,
  selected,
}: EdgeProps<RoutedStepEdge>) {
  const { screenToFlowPosition, setEdges } = useReactFlow()
  const [hovered, setHovered] = useState(false)
  const [dragging, setDragging] = useState(false)
  const hideTimer = useRef<number | null>(null)
  const stored = data?.points ?? []
  const sY = sourceY + slotOffset(data?.sourceSlot)
  const tY = targetY + slotOffset(data?.targetSlot)
  const corners = buildPolyline(sourceX, sY, targetX, tY, stored)
  const path = roundedPath(corners, CORNER_RADIUS)
  const showHandles = hovered || dragging || selected

  const reveal = useCallback(() => {
    if (hideTimer.current) window.clearTimeout(hideTimer.current)
    setHovered(true)
  }, [])

  const conceal = useCallback(() => {
    if (hideTimer.current) window.clearTimeout(hideTimer.current)
    hideTimer.current = window.setTimeout(() => setHovered(false), 120)
  }, [])

  const preview = useCallback(
    (points: RoutePoint[]) => {
      setEdges((current) =>
        current.map((edge) =>
          edge.id === id ? { ...edge, data: { ...edge.data, points } } : edge,
        ),
      )
    },
    [id, setEdges],
  )

  const resetRoute = useCallback(() => {
    preview([])
    data?.onRouteCommit?.(id, source, target, [])
  }, [data, id, preview, source, target])

  const segments = corners.slice(0, -1).map((start, index) => {
    const end = corners[index + 1]
    return {
      index,
      horizontal: isHorizontal(start, end),
      length: Math.hypot(end.x - start.x, end.y - start.y),
      x: (start.x + end.x) / 2,
      y: (start.y + end.y) / 2,
    }
  })

  const hasCustomRoute = stored.length > 0
  const resetAnchor = midpoint(corners)
  const isHighlighted = showHandles || Boolean(data?.highlighted)
  const customMarkerColor = isHighlighted ? 'var(--primary)' : data?.markerColor
  const customMarkerId = `edge-arrow-custom-${id}`
  const edgeStyle = isHighlighted
    ? { ...style, stroke: 'var(--primary)', strokeWidth: 2.5, opacity: 1 }
    : style

  return (
    <>
      {customMarkerColor && markerEnd ? (
        <defs>
          <marker
            id={customMarkerId}
            className="react-flow__arrowhead"
            markerWidth={16}
            markerHeight={16}
            viewBox="-10 -10 20 20"
            markerUnits="strokeWidth"
            orient="auto-start-reverse"
            refX={0}
            refY={0}
          >
            <polyline
              className="arrowclosed"
              strokeLinecap="round"
              strokeLinejoin="round"
              points="-5,-4 0,0 -5,4 -5,-4"
              style={{ strokeWidth: 1, stroke: customMarkerColor, fill: customMarkerColor }}
            />
          </marker>
        </defs>
      ) : null}
      <BaseEdge
        id={id}
        path={path}
        markerEnd={customMarkerColor && markerEnd ? `url(#${customMarkerId})` : markerEnd}
        markerStart={markerStart}
        style={edgeStyle}
        interactionWidth={interactionWidth}
      />
      <path
        d={path}
        fill="none"
        stroke="transparent"
        strokeWidth={18}
        data-edge-active={isHighlighted ? 'true' : undefined}
        className="nodrag nopan"
        style={{ pointerEvents: 'stroke' }}
        onMouseEnter={reveal}
        onMouseLeave={conceal}
      />
      {showHandles ? (
        <EdgeLabelRenderer>
          {segments
            .filter((segment) => segment.length >= 12)
            .map((segment) => (
              <button
                key={`${id}-${segment.index}`}
                type="button"
                aria-label="Adjust connector"
                data-segment={segment.index}
                data-axis={segment.horizontal ? 'horizontal' : 'vertical'}
                className="nodrag nopan absolute size-2.5 rounded-full border border-background bg-primary"
                style={{
                  transform: `translate(-50%, -50%) translate(${segment.x}px, ${segment.y}px)`,
                  pointerEvents: 'all',
                  cursor: segment.horizontal ? 'ns-resize' : 'ew-resize',
                }}
                onMouseEnter={reveal}
                onMouseLeave={conceal}
                onPointerDown={(event) => {
                  event.stopPropagation()
                  event.preventDefault()
                  const startPolyline = corners
                  const segmentIndex = segment.index
                  setDragging(true)
                  reveal()
                  const move = (moveEvent: PointerEvent) => {
                    const pointer = screenToFlowPosition({ x: moveEvent.clientX, y: moveEvent.clientY })
                    preview(moveSegment(startPolyline, segmentIndex, pointer).slice(1, -1))
                  }
                  const up = (upEvent: PointerEvent) => {
                    window.removeEventListener('pointermove', move)
                    window.removeEventListener('pointerup', up)
                    const pointer = screenToFlowPosition({ x: upEvent.clientX, y: upEvent.clientY })
                    const next = moveSegment(startPolyline, segmentIndex, pointer).slice(1, -1)
                    preview(next)
                    setDragging(false)
                    data?.onRouteCommit?.(id, source, target, next)
                  }
                  window.addEventListener('pointermove', move)
                  window.addEventListener('pointerup', up)
                }}
              />
            ))}
          {hasCustomRoute ? (
            <button
              type="button"
              aria-label="Reset connector"
              title="Reset connector"
              className="nodrag nopan absolute grid size-5 place-items-center rounded-full border border-border bg-card text-muted-foreground shadow-sm transition-colors hover:text-foreground"
              style={{
                transform: `translate(-50%, -50%) translate(${resetAnchor.x}px, ${resetAnchor.y}px)`,
                pointerEvents: 'all',
                cursor: 'pointer',
              }}
              onMouseEnter={reveal}
              onMouseLeave={conceal}
              onPointerDown={(event) => {
                event.stopPropagation()
                event.preventDefault()
                resetRoute()
              }}
            >
              <RotateCcwIcon className="size-3" />
            </button>
          ) : null}
        </EdgeLabelRenderer>
      ) : null}
    </>
  )
}
