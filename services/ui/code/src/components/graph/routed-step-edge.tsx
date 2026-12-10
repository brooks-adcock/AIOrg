import { useCallback, useState } from 'react'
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

function isMostlyHorizontal(sourceX: number, sourceY: number, targetX: number, targetY: number) {
  return Math.abs(targetX - sourceX) >= Math.abs(targetY - sourceY)
}

function routePoints(
  sourceX: number,
  sourceY: number,
  targetX: number,
  targetY: number,
  point: RoutePoint | undefined,
): RoutePoint[] {
  if (isMostlyHorizontal(sourceX, sourceY, targetX, targetY)) {
    const bendX = point?.x ?? (sourceX + targetX) / 2
    return [
      { x: sourceX, y: sourceY },
      { x: bendX, y: sourceY },
      { x: bendX, y: targetY },
      { x: targetX, y: targetY },
    ]
  }
  const bendY = point?.y ?? (sourceY + targetY) / 2
  return [
    { x: sourceX, y: sourceY },
    { x: sourceX, y: bendY },
    { x: targetX, y: bendY },
    { x: targetX, y: targetY },
  ]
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

function handlePosition(
  sourceX: number,
  sourceY: number,
  targetX: number,
  targetY: number,
  point: RoutePoint | undefined,
): RoutePoint {
  if (isMostlyHorizontal(sourceX, sourceY, targetX, targetY)) {
    return {
      x: point?.x ?? (sourceX + targetX) / 2,
      y: (sourceY + targetY) / 2,
    }
  }
  return {
    x: (sourceX + targetX) / 2,
    y: point?.y ?? (sourceY + targetY) / 2,
  }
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
}: EdgeProps<RoutedStepEdge>) {
  const { screenToFlowPosition, setEdges } = useReactFlow()
  const [dragging, setDragging] = useState(false)
  const stored = data?.points?.[0]
  const corners = routePoints(sourceX, sourceY, targetX, targetY, stored)
  const path = roundedPath(corners, CORNER_RADIUS)
  const handle = handlePosition(sourceX, sourceY, targetX, targetY, stored)

  const pointFromEvent = useCallback(
    (event: PointerEvent): RoutePoint => {
      const flow = screenToFlowPosition({ x: event.clientX, y: event.clientY })
      if (isMostlyHorizontal(sourceX, sourceY, targetX, targetY)) {
        return { x: flow.x, y: (sourceY + targetY) / 2 }
      }
      return { x: (sourceX + targetX) / 2, y: flow.y }
    },
    [screenToFlowPosition, sourceX, sourceY, targetX, targetY],
  )

  const preview = useCallback(
    (point: RoutePoint) => {
      setEdges((current) =>
        current.map((edge) =>
          edge.id === id ? { ...edge, data: { ...edge.data, points: [point] } } : edge,
        ),
      )
    },
    [id, setEdges],
  )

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
      <EdgeLabelRenderer>
        <button
          type="button"
          aria-label="Adjust connector"
          className="nodrag nopan absolute size-2.5 cursor-grab rounded-full border border-border bg-card"
          style={{
            transform: `translate(-50%, -50%) translate(${handle.x}px, ${handle.y}px)`,
            pointerEvents: 'all',
            cursor: dragging ? 'grabbing' : 'grab',
          }}
          onPointerDown={(event) => {
            event.stopPropagation()
            event.preventDefault()
            setDragging(true)
            const move = (moveEvent: PointerEvent) => preview(pointFromEvent(moveEvent))
            const up = (upEvent: PointerEvent) => {
              window.removeEventListener('pointermove', move)
              window.removeEventListener('pointerup', up)
              const point = pointFromEvent(upEvent)
              preview(point)
              setDragging(false)
              data?.onRouteCommit?.(id, source, target, [point])
            }
            window.addEventListener('pointermove', move)
            window.addEventListener('pointerup', up)
          }}
        />
      </EdgeLabelRenderer>
    </>
  )
}
