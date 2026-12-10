import { useCallback, useRef, useState } from 'react'
import {
  BaseEdge,
  EdgeLabelRenderer,
  useReactFlow,
  type Edge,
  type EdgeProps,
} from '@xyflow/react'

export type RoutePoint = { x: number; y: number }

export type RoutedStepEdgeData = {
  points?: RoutePoint[]
  onRouteCommit?: (edgeId: string, source: string, target: string, points: RoutePoint[]) => void
}

export type RoutedStepEdge = Edge<RoutedStepEdgeData, 'routedStep'>

const CORNER_RADIUS = 8
const STUB = 16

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
  const corners = buildPolyline(sourceX, sourceY, targetX, targetY, stored)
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

  return (
    <>
      <BaseEdge
        id={id}
        path={path}
        markerEnd={markerEnd}
        markerStart={markerStart}
        style={style}
        interactionWidth={interactionWidth}
      />
      <path
        d={path}
        fill="none"
        stroke="transparent"
        strokeWidth={18}
        className="nodrag nopan"
        style={{ pointerEvents: 'stroke' }}
        onMouseEnter={reveal}
        onMouseLeave={conceal}
        onPointerDown={(event) => {
          if (!event.shiftKey) return
          event.stopPropagation()
          event.preventDefault()
          resetRoute()
        }}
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
                className="nodrag nopan absolute size-2.5 rounded-full border border-background bg-muted-foreground"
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
                  if (event.shiftKey) {
                    resetRoute()
                    return
                  }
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
        </EdgeLabelRenderer>
      ) : null}
    </>
  )
}
