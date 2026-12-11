import type { GraphFlowNode } from '@/components/graph/graph-node'
import type { RoutePoint, RoutedStepEdge } from '@/components/graph/routed-step-edge'
import { sortDepartments } from '@/lib/graph-types'

const FALLBACK_WIDTH = 224
const FALLBACK_HEIGHT = 136

export const GRID = 20
export const LANE_LABEL_GUTTER = 180
export const LANE_PAD_Y = 40
export const ROW_GAP = 80
export const LANE_GAP = 80
export const NODE_H_GAP = 20

const FIRST_LANE_TOP = 40
const SLOT_GAP = 14
const NODE_PAD = 10
const TRACK_GAP = 10
const COL_GAP_INSET = 16

export type HorizCorridor = { yMin: number; yMax: number }

export type LaidOutGraph = {
  nodes: GraphFlowNode[]
  edges: RoutedStepEdge[]
}

type ValidEdge = RoutedStepEdge & { source: string; target: string }

type UsedH = { y: number; x1: number; x2: number; edgeId: string }
type UsedV = { x: number; y1: number; y2: number; edgeId: string }

type RouteCandidate = {
  points: RoutePoint[]
  score: number
  segments: Array<[{ x: number; y: number }, { x: number; y: number }]>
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

/** Track coordinates in 10px steps ordered from center outward within [lo, hi]. */
function tracksInRange(lo: number, hi: number): number[] {
  if (hi < lo) return [Math.round((lo + hi) / 2)]
  const center = Math.round((lo + hi) / 2)
  const span = Math.max(center - lo, hi - center)
  const tracks: number[] = [center]
  for (let d = TRACK_GAP; d <= span; d += TRACK_GAP) {
    if (center - d >= lo) tracks.push(center - d)
    if (center + d <= hi) tracks.push(center + d)
  }
  return tracks
}

function hTracksFromCorridors(corridors: HorizCorridor[]): number[] {
  const out: number[] = []
  for (const { yMin, yMax } of corridors) {
    for (const y of tracksInRange(yMin, yMax)) out.push(y)
  }
  return out
}

function routeConnect(from: RoutePoint, to: RoutePoint, leaveHorizontal: boolean): RoutePoint[] {
  if (Math.abs(from.x - to.x) < 0.5 || Math.abs(from.y - to.y) < 0.5) return []
  return leaveHorizontal ? [{ x: to.x, y: from.y }] : [{ x: from.x, y: to.y }]
}

function departmentKey(node: GraphFlowNode): string {
  const raw = (node.data.department || 'unassigned').trim().toLowerCase()
  return raw || 'unassigned'
}

function isContext(node: GraphFlowNode): boolean {
  if (node.data.nodeType === 'context') return true
  const kind = node.data.kind
  return kind === 'document' || kind === 'guidance' || kind === 'collection'
}

function isAgent(node: GraphFlowNode): boolean {
  if (node.data.nodeType === 'agent') return true
  return node.data.kind === 'agent-llm' || node.data.kind === 'agent-specialist'
}

function slotOffset(slot?: { slot: number; count: number }): number {
  if (!slot || slot.count <= 1) return 0
  return (slot.slot - (slot.count - 1) / 2) * SLOT_GAP
}

// ——— Phase 1: cycle breaking ———

function breakCycles(
  nodes: GraphFlowNode[],
  validEdges: ValidEdge[],
  deptOrder: string[],
): { dagEdges: ValidEdge[]; backEdgeIds: Set<string> } {
  const nodeById = new Map(nodes.map((n) => [n.id, n]))
  const deptIndex = new Map(deptOrder.map((d, i) => [d, i]))
  const deptIdx = (id: string) => deptIndex.get(departmentKey(nodeById.get(id)!)) ?? deptOrder.length

  const outDegreeAll = new Map<string, number>()
  for (const e of validEdges) {
    outDegreeAll.set(e.source, (outDegreeAll.get(e.source) ?? 0) + 1)
  }

  function scoreEdge(e: ValidEdge): number {
    const source = nodeById.get(e.source)!
    const target = nodeById.get(e.target)!
    let score = 0
    if (deptIdx(e.source) > deptIdx(e.target)) score += 50
    if (isContext(source) && isAgent(target) && (outDegreeAll.get(e.source) ?? 0) > 1) score += 30
    if (isAgent(source) && isContext(target)) {
      if (/sync/i.test(source.data.title ?? '')) score += 40
      else score -= 200
    }
    if (target.data.kind === 'connector') score -= 200
    return score
  }

  let dagEdges = [...validEdges]
  const backEdgeIds = new Set<string>()

  const findCycleEdge = (): ValidEdge | null => {
    const adj = new Map<string, string[]>()
    for (const e of dagEdges) {
      const list = adj.get(e.source) ?? []
      list.push(e.target)
      adj.set(e.source, list)
    }

    const color = new Map<string, 0 | 1 | 2>()
    const stack: string[] = []
    let found: ValidEdge | null = null

    const dfs = (u: string): boolean => {
      color.set(u, 1)
      stack.push(u)
      for (const v of adj.get(u) ?? []) {
        const c = color.get(v) ?? 0
        if (c === 1) {
          const vIdx = stack.indexOf(v)
          const cycleNodes = stack.slice(vIdx)
          const cycleNodeSet = new Set(cycleNodes)
          cycleNodeSet.add(v)
          const cycleEdges = dagEdges.filter((e) => cycleNodeSet.has(e.source) && cycleNodeSet.has(e.target))
          if (!cycleEdges.length) return true
          let best = cycleEdges[0]!
          let bestScore = scoreEdge(best)
          for (const ce of cycleEdges) {
            const s = scoreEdge(ce)
            if (s > bestScore) {
              bestScore = s
              best = ce
            }
          }
          found = best
          return true
        }
        if (c === 0 && dfs(v)) return true
      }
      stack.pop()
      color.set(u, 2)
      return false
    }

    for (const n of nodes) {
      if ((color.get(n.id) ?? 0) === 0 && dfs(n.id)) break
    }
    return found
  }

  for (;;) {
    const edgeToRemove = findCycleEdge()
    if (!edgeToRemove) break
    backEdgeIds.add(edgeToRemove.id)
    dagEdges = dagEdges.filter((e) => e.id !== edgeToRemove.id)
  }

  return { dagEdges, backEdgeIds }
}

// ——— Phase 2: ranks & block shifting ———

function edgePullWeight(e: ValidEdge, dagEdges: ValidEdge[], nodeById: Map<string, GraphFlowNode>): number {
  const source = nodeById.get(e.source)!
  const target = nodeById.get(e.target)!
  if (source.data.kind === 'guidance') {
    const out = dagEdges.filter((x) => x.source === e.source).length
    return out === 1 ? 8 : 0.2
  }
  if (isAgent(source) && (isContext(target) || target.data.kind === 'connector')) return 20
  if (source.data.kind === 'connector' && isContext(target)) return 8
  if (departmentKey(source) === departmentKey(target)) return 3
  return 1.5
}

function assignRanks(dagEdges: ValidEdge[], nodes: GraphFlowNode[]): Map<string, number> {
  const nodeById = new Map(nodes.map((n) => [n.id, n]))
  const rank = new Map<string, number>()
  for (const n of nodes) rank.set(n.id, 0)

  let changed = true
  while (changed) {
    changed = false
    for (const e of dagEdges) {
      const next = rank.get(e.source)! + 1
      if (next > rank.get(e.target)!) {
        rank.set(e.target, next)
        changed = true
      }
    }
  }

  const weightOf = (e: ValidEdge) => edgePullWeight(e, dagEdges, nodeById)

  // Candidate blocks: singletons + tight agent → output pairs
  const blocks: Set<string>[] = nodes.map((n) => new Set([n.id]))
  for (const e of dagEdges) {
    const s = nodeById.get(e.source)!
    const t = nodeById.get(e.target)!
    if (isAgent(s) && (isContext(t) || t.data.kind === 'connector')) {
      blocks.push(new Set([e.source, e.target]))
    }
  }

  for (let pass = 0; pass < 80; pass += 1) {
    let moved = false
    for (const block of blocks) {
      let inWeight = 0
      let outWeight = 0
      let deltaMin = Number.NEGATIVE_INFINITY
      let deltaMax = Number.POSITIVE_INFINITY

      for (const e of dagEdges) {
        const w = weightOf(e)
        if (block.has(e.target) && !block.has(e.source)) {
          inWeight += w
          const need = rank.get(e.source)! + 1 - rank.get(e.target)!
          deltaMin = Math.max(deltaMin, need)
        }
        if (block.has(e.source) && !block.has(e.target)) {
          outWeight += w
          const cap = rank.get(e.target)! - 1 - rank.get(e.source)!
          deltaMax = Math.min(deltaMax, cap)
        }
      }

      if (deltaMin === Number.NEGATIVE_INFINITY) {
        deltaMin = -Math.min(...[...block].map((id) => rank.get(id)!))
      }
      if (deltaMin > deltaMax) continue

      if (outWeight > inWeight && deltaMax > 0 && Number.isFinite(deltaMax)) {
        const shift = Math.floor(deltaMax)
        if (shift > 0) {
          for (const id of block) rank.set(id, rank.get(id)! + shift)
          moved = true
        }
      } else if (inWeight > outWeight && deltaMin < 0 && Number.isFinite(deltaMin)) {
        const shift = Math.ceil(deltaMin)
        if (shift < 0) {
          for (const id of block) rank.set(id, rank.get(id)! + shift)
          moved = true
        }
      }
    }
    if (!moved) break
  }

  // Agent–output pairs should stay adjacent
  for (const e of dagEdges) {
    const s = nodeById.get(e.source)!
    const t = nodeById.get(e.target)!
    if (isAgent(s) && (isContext(t) || t.data.kind === 'connector')) {
      const rs = rank.get(e.source)!
      const rt = rank.get(e.target)!
      if (rt < rs + 1) rank.set(e.target, rs + 1)
    }
  }

  const minRank = Math.min(...rank.values())
  for (const n of nodes) rank.set(n.id, rank.get(n.id)! - minRank)

  let maxCol = Math.max(...rank.values())
  const remap = new Map<number, number>()
  let next = 0
  for (let c = 0; c <= maxCol; c += 1) {
    const has = [...rank.values()].some((r) => r === c)
    if (has) {
      remap.set(c, next)
      next += 1
    }
  }
  for (const n of nodes) rank.set(n.id, remap.get(rank.get(n.id)!) ?? 0)

  return rank
}

// ——— Phase 3: row packing ———

type Chain = {
  ids: string[]
  minCol: number
  maxCol: number
  avgGravity: number
  row: number
}

function layoutLanes(
  nodes: GraphFlowNode[],
  dagEdges: ValidEdge[],
  backEdgeIds: Set<string>,
  rank: Map<string, number>,
  validEdges: ValidEdge[],
): {
  positions: Map<string, { x: number; y: number }>
  horizCorridors: HorizCorridor[]
  colStep: number
  maxNodeWidth: number
} {
  const nodeById = new Map(nodes.map((n) => [n.id, n]))
  const deptOrder = sortDepartments(nodes.map((n) => departmentKey(n)))
  const deptIndex = new Map(deptOrder.map((d, i) => [d, i]))

  let maxNodeWidth = 0
  for (const n of nodes) maxNodeWidth = Math.max(maxNodeWidth, nodeSize(n).width)
  const COL_STEP = Math.max(340, snapToGrid(maxNodeWidth + 116))

  const gravity = new Map<string, number>()
  for (const n of nodes) {
    const myDept = deptIndex.get(departmentKey(n)) ?? deptOrder.length
    let g = 0
    for (const e of validEdges) {
      if (e.source !== n.id && e.target !== n.id) continue
      const otherId = e.source === n.id ? e.target : e.source
      const otherDept = deptIndex.get(departmentKey(nodeById.get(otherId)!)) ?? deptOrder.length
      if (otherDept < myDept) g -= 1.5
      if (otherDept > myDept) g += 1.5
      if (backEdgeIds.has(e.id)) g += 4
    }
    gravity.set(n.id, g)
  }

  const positions = new Map<string, { x: number; y: number }>()
  const horizCorridors: HorizCorridor[] = []
  let laneTop = snapToGrid(FIRST_LANE_TOP)

  horizCorridors.push({ yMin: laneTop - 80, yMax: laneTop - 16 })

  for (const dept of deptOrder) {
    const deptNodes = nodes.filter((n) => departmentKey(n) === dept)
    if (!deptNodes.length) continue

    const deptIds = new Set(deptNodes.map((n) => n.id))
    const intraDag = dagEdges.filter(
      (e) => deptIds.has(e.source) && deptIds.has(e.target) && rank.get(e.target)! - rank.get(e.source)! <= 2,
    )

    intraDag.sort((a, b) => {
      const da = rank.get(a.target)! - rank.get(a.source)!
      const db = rank.get(b.target)! - rank.get(b.source)!
      if (da !== db) return da - db
      return Math.abs(gravity.get(a.source)! - gravity.get(a.target)!) -
        Math.abs(gravity.get(b.source)! - gravity.get(b.target)!)
    })

    const outLink = new Map<string, string>()
    const inLink = new Map<string, string>()
    for (const e of intraDag) {
      if (outLink.has(e.source) || inLink.has(e.target)) continue
      outLink.set(e.source, e.target)
      inLink.set(e.target, e.source)
    }

    const chainStart = deptNodes
      .map((n) => n.id)
      .filter((id) => !inLink.has(id))
    const visited = new Set<string>()
    const chains: Chain[] = []

    const walkChain = (startId: string): string[] => {
      const ids: string[] = []
      let cur: string | undefined = startId
      while (cur && !visited.has(cur)) {
        visited.add(cur)
        ids.push(cur)
        const next = outLink.get(cur)
        if (!next || visited.has(next)) break
        cur = next
      }
      return ids
    }

    for (const id of chainStart) {
      const ids = walkChain(id)
      if (!ids.length) continue
      const cols = ids.map((x) => rank.get(x)!)
      chains.push({
        ids,
        minCol: Math.min(...cols),
        maxCol: Math.max(...cols),
        avgGravity: ids.reduce((s, x) => s + gravity.get(x)!, 0) / ids.length,
        row: 0,
      })
    }
    for (const n of deptNodes) {
      if (!visited.has(n.id)) {
        const ids = [n.id]
        visited.add(n.id)
        const c = rank.get(n.id)!
        chains.push({ ids, minCol: c, maxCol: c, avgGravity: gravity.get(n.id)!, row: 0 })
      }
    }

    chains.sort((a, b) => {
      if (a.avgGravity !== b.avgGravity) return a.avgGravity - b.avgGravity
      return a.minCol - b.minCol
    })

    type RowIntervals = { intervals: [number, number][]; chains: Chain[] }
    const rows: RowIntervals[] = []

    const fits = (chain: Chain, intervals: [number, number][]) => {
      for (const [a, b] of intervals) {
        if (!(chain.maxCol < a || chain.minCol > b)) return false
      }
      return true
    }

    for (const chain of chains) {
      let row = rows.find((r) => fits(chain, r.intervals))
      if (!row) {
        row = { intervals: [], chains: [] }
        rows.push(row)
      }
      row.intervals.push([chain.minCol, chain.maxCol])
      row.chains.push(chain)
      chain.row = rows.indexOf(row)
    }

    const neighborRows = (chain: Chain): number[] => {
      const deptSet = new Set(chain.ids)
      const rows: number[] = []
      for (const e of dagEdges) {
        if (!deptSet.has(e.source) && !deptSet.has(e.target)) continue
        if (!deptIds.has(e.source) || !deptIds.has(e.target)) continue
        const other = deptSet.has(e.source) ? e.target : e.source
        const otherChain = chains.find((c) => c.ids.includes(other))
        if (otherChain) rows.push(otherChain.row)
      }
      return rows
    }

    for (let pass = 0; pass < 10; pass += 1) {
      for (const chain of chains) {
        const nb = neighborRows(chain)
        if (!nb.length) continue
        const targetR = Math.round(nb.reduce((s, x) => s + x, 0) / nb.length)
        if (targetR === chain.row) continue
        const targetRow = rows[targetR]
        if (targetRow && fits(chain, targetRow.intervals)) {
          rows[chain.row].intervals = rows[chain.row].intervals.filter(
            ([a, b]) => !(chain.minCol === a && chain.maxCol === b),
          )
          rows[chain.row].chains = rows[chain.row].chains.filter((c) => c !== chain)
          targetRow.intervals.push([chain.minCol, chain.maxCol])
          targetRow.chains.push(chain)
          chain.row = targetR
        }
      }
    }

    const activeRows = rows.filter((r) => r.chains.length > 0)
    let rowY = snapToGrid(laneTop + LANE_PAD_Y)
    const rowHeights: number[] = []

    for (let ri = 0; ri < activeRows.length; ri += 1) {
      const row = activeRows[ri]
      let maxH = 0
      for (const chain of row.chains) {
        for (const id of chain.ids) {
          const n = nodeById.get(id)!
          const col = rank.get(id)!
          const x = snapToGrid(LANE_LABEL_GUTTER + col * COL_STEP)
          const y = snapToGrid(rowY)
          positions.set(id, { x, y })
          maxH = Math.max(maxH, nodeSize(n).height)
        }
      }
      rowHeights.push(maxH)
      if (ri + 1 < activeRows.length) {
        horizCorridors.push({
          yMin: rowY + maxH + 12,
          yMax: rowY + maxH + ROW_GAP - 12,
        })
      }
      rowY = snapToGrid(rowY + maxH + ROW_GAP)
    }

    if (rowHeights.length) {
      const laneBottom = snapToGrid(rowY - ROW_GAP + LANE_PAD_Y)
      horizCorridors.push({
        yMin: laneBottom - LANE_PAD_Y + 14,
        yMax: laneBottom + LANE_GAP + LANE_PAD_Y - 14,
      })
      laneTop = snapToGrid(laneBottom + LANE_GAP)
    }
  }

  return { positions, horizCorridors, colStep: COL_STEP, maxNodeWidth }
}

// ——— Phase 4: routing ———

function computeSlots(
  nodes: GraphFlowNode[],
  edges: RoutedStepEdge[],
  positions: Map<string, { x: number; y: number }>,
): Map<string, { sourceSlot?: { slot: number; count: number }; targetSlot?: { slot: number; count: number } }> {
  const centerY = new Map<string, number>()
  for (const node of nodes) {
    const { height } = nodeSize(node)
    const pos = positions.get(node.id)!
    centerY.set(node.id, pos.y + height / 2)
  }
  const bySource = new Map<string, RoutedStepEdge[]>()
  const byTarget = new Map<string, RoutedStepEdge[]>()
  for (const edge of edges) {
    ;(bySource.get(edge.source) ?? bySource.set(edge.source, []).get(edge.source)!).push(edge)
    ;(byTarget.get(edge.target) ?? byTarget.set(edge.target, []).get(edge.target)!).push(edge)
  }
  const slots = new Map<string, { sourceSlot?: { slot: number; count: number }; targetSlot?: { slot: number; count: number } }>()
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
  return slots
}

function segmentsFromRoute(
  sX: number,
  sY: number,
  tX: number,
  tY: number,
  points: RoutePoint[],
): Array<[{ x: number; y: number }, { x: number; y: number }]> {
  const source = { x: sX, y: sY }
  const target = { x: tX, y: tY }
  const stored = points
  const corners =
    stored.length === 0
      ? []
      : stored.length === 1
        ? Math.abs(tX - sX) >= Math.abs(tY - sY)
          ? [
              { x: stored[0].x, y: sY },
              { x: stored[0].x, y: tY },
            ]
          : [
              { x: sX, y: stored[0].y },
              { x: tX, y: stored[0].y },
            ]
        : stored
  const first = corners[0]
  const last = corners[corners.length - 1]
  const poly: RoutePoint[] = [
    source,
    ...(first ? routeConnect(source, first, true) : []),
    ...corners,
    ...(last ? routeConnect(last, target, false) : []),
    target,
  ]

  const deduped: RoutePoint[] = []
  for (const point of poly) {
    const prev = deduped[deduped.length - 1]
    if (prev && Math.abs(prev.x - point.x) < 0.5 && Math.abs(prev.y - point.y) < 0.5) continue
    deduped.push(point)
  }

  const out: Array<[{ x: number; y: number }, { x: number; y: number }]> = []
  for (let i = 0; i < deduped.length - 1; i += 1) {
    const a = deduped[i]!
    const b = deduped[i + 1]!
    if (Math.abs(a.x - b.x) > 0.5 || Math.abs(a.y - b.y) > 0.5) out.push([a, b])
  }
  return out
}

function manhattanLen(segs: Array<[{ x: number; y: number }, { x: number; y: number }]>): number {
  return segs.reduce((s, [a, b]) => s + Math.abs(a.x - b.x) + Math.abs(a.y - b.y), 0)
}

function countCrossings(
  segs: Array<[{ x: number; y: number }, { x: number; y: number }]>,
  usedH: UsedH[],
  usedV: UsedV[],
): number {
  let cross = 0
  for (const [a, b] of segs) {
    const horizontal = Math.abs(a.y - b.y) < 0.5
    if (horizontal) {
      const y = a.y
      const xLo = Math.min(a.x, b.x)
      const xHi = Math.max(a.x, b.x)
      for (const v of usedV) {
        if (xLo < v.x && v.x < xHi && Math.min(v.y1, v.y2) < y && y < Math.max(v.y1, v.y2)) cross += 1
      }
    } else {
      const x = a.x
      const yLo = Math.min(a.y, b.y)
      const yHi = Math.max(a.y, b.y)
      for (const h of usedH) {
        if (yLo < h.y && h.y < yHi && Math.min(h.x1, h.x2) < x && x < Math.max(h.x1, h.x2)) cross += 1
      }
    }
  }
  return cross
}

function routeEdges(
  nodes: GraphFlowNode[],
  edges: ValidEdge[],
  positions: Map<string, { x: number; y: number }>,
  rank: Map<string, number>,
  backEdgeIds: Set<string>,
  horizCorridors: HorizCorridor[],
  colStep: number,
  maxNodeWidth: number,
  slots: ReturnType<typeof computeSlots>,
): Map<string, RoutePoint[]> {
  const nodeById = new Map(nodes.map((n) => [n.id, n]))

  const colLeft = (c: number) => LANE_LABEL_GUTTER + c * colStep
  const colRight = (c: number) => colLeft(c) + maxNodeWidth

  const allHTracks = hTracksFromCorridors(horizCorridors)

  const vTracksForGap = (c: number): number[] => {
    const lo = colRight(c) + COL_GAP_INSET
    const hi = colLeft(c + 1) - COL_GAP_INSET
    if (hi <= lo) return tracksInRange(colRight(c) + 8, colLeft(c + 1) - 8)
    return tracksInRange(lo, hi)
  }

  const nodeBoxes = new Map(
    nodes.map((n) => {
      const pos = positions.get(n.id)!
      const { width, height } = nodeSize(n)
      return [
        n.id,
        {
          x1: pos.x - NODE_PAD,
          y1: pos.y - NODE_PAD,
          x2: pos.x + width + NODE_PAD,
          y2: pos.y + height + NODE_PAD,
        },
      ]
    }),
  )

  const segmentHitsBox = (
    ax: number,
    ay: number,
    bx: number,
    by: number,
    box: { x1: number; y1: number; x2: number; y2: number },
  ): boolean => {
    const horizontal = Math.abs(ay - by) < 0.5
    if (horizontal) {
      const y = ay
      if (y <= box.y1 || y >= box.y2) return false
      const xLo = Math.min(ax, bx)
      const xHi = Math.max(ax, bx)
      return xLo < box.x2 && xHi > box.x1
    }
    const x = ax
    if (x <= box.x1 || x >= box.x2) return false
    const yLo = Math.min(ay, by)
    const yHi = Math.max(ay, by)
    return yLo < box.y2 && yHi > box.y1
  }

  const segmentValid = (
    ax: number,
    ay: number,
    bx: number,
    by: number,
    edgeId: string,
    sourceId: string,
    targetId: string,
    usedH: UsedH[],
    usedV: UsedV[],
    segIndex: number,
    segCount: number,
  ): boolean => {
    const h = Math.abs(ay - by) < 0.5
    if (h) {
      const y = ay
      const x1 = Math.min(ax, bx)
      const x2 = Math.max(ax, bx)
      for (const s of usedH) {
        if (s.edgeId === edgeId) continue
        if (Math.abs(s.y - y) < TRACK_GAP && Math.max(x1, s.x1) < Math.min(x2, s.x2) - 1) return false
      }
    } else {
      const x = ax
      const y1 = Math.min(ay, by)
      const y2 = Math.max(ay, by)
      for (const s of usedV) {
        if (s.edgeId === edgeId) continue
        if (Math.abs(s.x - x) < TRACK_GAP && Math.max(y1, s.y1) < Math.min(y2, s.y2) - 1) return false
      }
    }

    const isFirst = segIndex === 0
    const isLast = segIndex === segCount - 1
    const horizontal = Math.abs(ay - by) < 0.5
    const inCorridor = horizontal && horizCorridors.some((c) => ay >= c.yMin && ay <= c.yMax)
    if (!inCorridor) {
      for (const n of nodes) {
        const box = nodeBoxes.get(n.id)!
        if (n.id === sourceId && isFirst) continue
        if (n.id === targetId && isLast) continue
        if (segmentHitsBox(ax, ay, bx, by, box)) return false
      }
    }
    return true
  }

  const commitSegments = (
    segs: Array<[{ x: number; y: number }, { x: number; y: number }]>,
    edgeId: string,
    usedH: UsedH[],
    usedV: UsedV[],
  ) => {
    for (const [a, b] of segs) {
      if (Math.abs(a.y - b.y) < 0.5) {
        usedH.push({ y: a.y, x1: Math.min(a.x, b.x), x2: Math.max(a.x, b.x), edgeId })
      } else {
        usedV.push({ x: a.x, y1: Math.min(a.y, b.y), y2: Math.max(a.y, b.y), edgeId })
      }
    }
  }

  const removeSegments = (edgeId: string, usedH: UsedH[], usedV: UsedV[]) => {
    let i = usedH.length
    while (i--) if (usedH[i].edgeId === edgeId) usedH.splice(i, 1)
    i = usedV.length
    while (i--) if (usedV[i].edgeId === edgeId) usedV.splice(i, 1)
  }

  const rebuildTracks = (exceptId?: string) => {
    usedH.length = 0
    usedV.length = 0
    for (const edge of routeList) {
      if (edge.id === exceptId) continue
      if (!isDirectRoute(edge) && !(routes.get(edge.id)?.length)) continue
      const { sX, sY, tX, tY } = endpoint(edge)
      const segs = segmentsFromRoute(sX, sY, tX, tY, routes.get(edge.id) ?? [])
      commitSegments(segs, edge.id, usedH, usedV)
    }
  }

  const endpoint = (edge: ValidEdge) => {
    const slotInfo = slots.get(edge.id) ?? {}
    const sN = nodeById.get(edge.source)!
    const tN = nodeById.get(edge.target)!
    const sPos = positions.get(edge.source)!
    const tPos = positions.get(edge.target)!
    const sSize = nodeSize(sN)
    const tSize = nodeSize(tN)
    const sX = sPos.x + sSize.width
    const sY = sPos.y + sSize.height / 2 + slotOffset(slotInfo.sourceSlot)
    const tX = tPos.x
    const tY = tPos.y + tSize.height / 2 + slotOffset(slotInfo.targetSlot)
    return { sX, sY, tX, tY, sourceCol: rank.get(edge.source)!, targetCol: rank.get(edge.target)! }
  }

  const evaluate = (
    edge: ValidEdge,
    points: RoutePoint[],
    usedH: UsedH[],
    usedV: UsedV[],
    penalty: number,
  ): RouteCandidate | null => {
    const { sX, sY, tX, tY } = endpoint(edge)
    const segs = segmentsFromRoute(sX, sY, tX, tY, points)
    for (let si = 0; si < segs.length; si += 1) {
      const [a, b] = segs[si]!
      if (
        !segmentValid(a.x, a.y, b.x, b.y, edge.id, edge.source, edge.target, usedH, usedV, si, segs.length)
      )
        return null
    }
    const cross = countCrossings(segs, usedH, usedV)
    return { points, score: manhattanLen(segs) + penalty + cross * 500, segments: segs }
  }

  const tryUSRouteAt = (
    edge: ValidEdge,
    yH: number,
    usedH: UsedH[],
    usedV: UsedV[],
    extraVertical: boolean,
  ): RouteCandidate | null => {
    const { sX, sY, tX, tY, sourceCol, targetCol } = endpoint(edge)

    const vOutList = [...vTracksForGap(sourceCol)]
    tracksInRange(sX + 8, colRight(sourceCol) + 64).forEach((x) => {
      if (!vOutList.includes(x)) vOutList.push(x)
    })
    if (extraVertical) {
      const maxCol = Math.max(...rank.values())
      for (let c = 0; c <= maxCol; c += 1) {
        for (const x of vTracksForGap(c)) {
          if (x >= sX - 24 && !vOutList.includes(x)) vOutList.push(x)
        }
      }
    }

    const vInList = [...vTracksForGap(Math.max(0, targetCol - 1))]
    tracksInRange(colLeft(targetCol) - 64, tX - 8).forEach((x) => {
      if (!vInList.includes(x)) vInList.push(x)
    })
    if (extraVertical) {
      const maxCol = Math.max(...rank.values())
      for (let c = 0; c <= maxCol; c += 1) {
        for (const x of vTracksForGap(c)) {
          if (x <= tX + 24 && !vInList.includes(x)) vInList.push(x)
        }
      }
    }

    let vOut: number | undefined
    for (const x of vOutList) {
      if (!segmentValid(sX, sY, x, sY, edge.id, edge.source, edge.target, usedH, usedV, 0, 2)) continue
      if (!segmentValid(x, sY, x, yH, edge.id, edge.source, edge.target, usedH, usedV, 1, 2)) continue
      vOut = x
      break
    }
    if (vOut === undefined) return null

    let vIn: number | undefined
    for (const x of vInList) {
      if (!segmentValid(x, tY, tX, tY, edge.id, edge.source, edge.target, usedH, usedV, 1, 2)) continue
      if (!segmentValid(x, yH, x, tY, edge.id, edge.source, edge.target, usedH, usedV, 0, 2)) continue
      vIn = x
      break
    }
    if (vIn === undefined) return null

    if (!segmentValid(vOut, yH, vIn, yH, edge.id, edge.source, edge.target, usedH, usedV, 0, 1)) return null

    const pts = [
      { x: vOut, y: sY },
      { x: vOut, y: yH },
      { x: vIn, y: yH },
      { x: vIn, y: tY },
    ]
    return evaluate(edge, pts, usedH, usedV, 250)
  }

  const findBestCandidate = (
    edge: ValidEdge,
    usedH: UsedH[],
    usedV: UsedV[],
    hList: number[],
    deep: boolean,
  ): RouteCandidate | null => {
    const { sX, sY, tX, tY, sourceCol, targetCol } = endpoint(edge)
    let best: RouteCandidate | null = null
    const consider = (c: RouteCandidate | null) => {
      if (c && (!best || c.score < best.score)) best = c
    }

    if (tX > sX && Math.abs(sY - tY) < 0.5) consider(evaluate(edge, [], usedH, usedV, 0))

    if (tX > sX) {
      const gapCols =
        sourceCol + 1 === targetCol
          ? [sourceCol]
          : [sourceCol, targetCol - 1, ...Array.from({ length: Math.max(0, targetCol - sourceCol - 2) }, (_, i) => sourceCol + 1 + i)]
      const maxVertTries = deep ? 48 : 16
      let vertTried = 0
      for (const c of gapCols) {
        for (const xV of vTracksForGap(c)) {
          if (vertTried >= maxVertTries) break
          const cand = evaluate(
            edge,
            [
              { x: xV, y: sY },
              { x: xV, y: tY },
            ],
            usedH,
            usedV,
            0,
          )
          if (!cand) continue
          consider(cand)
          vertTried += 1
        }
      }
    }

    const sortedH = [...hList].sort(
      (a, b) => Math.abs(a - sY) + Math.abs(a - tY) - (Math.abs(b - sY) + Math.abs(b - tY)),
    )
    const maxHTries = sortedH.length

    let hTried = 0
    for (const yH of sortedH) {
      if (hTried >= maxHTries) break
      const cand = tryUSRouteAt(edge, yH, usedH, usedV, deep)
      if (!cand) continue
      consider(cand)
      hTried += 1
    }

    return best
  }

  const isDirectRoute = (edge: ValidEdge) => {
    const { sX, sY, tX, tY } = endpoint(edge)
    return tX > sX && Math.abs(sY - tY) < 0.5
  }

  const usedH: UsedH[] = []
  const usedV: UsedV[] = []
  const routes = new Map<string, RoutePoint[]>()

  const sortEdges = (list: ValidEdge[]) =>
    [...list].sort((a, b) => {
      const ab = backEdgeIds.has(a.id) ? 1 : 0
      const bb = backEdgeIds.has(b.id) ? 1 : 0
      if (ab !== bb) return ab - bb
      const ea = endpoint(a)
      const eb = endpoint(b)
      return Math.abs(ea.tX - ea.sX) + Math.abs(ea.tY - ea.sY) - (Math.abs(eb.tX - eb.sX) + Math.abs(eb.tY - eb.sY))
    })

  const routeList = sortEdges(edges)

  const pickAndCommit = (edge: ValidEdge, deep = false): boolean => {
    const best = findBestCandidate(edge, usedH, usedV, allHTracks, deep)
    if (!best) {
      routes.set(edge.id, [])
      return false
    }
    routes.set(edge.id, best.points)
    commitSegments(best.segments, edge.id, usedH, usedV)
    return true
  }

  for (const e of routeList) pickAndCommit(e)
  for (let pass = 0; pass < 2; pass += 1) {
    for (const e of routeList) {
      removeSegments(e.id, usedH, usedV)
      pickAndCommit(e)
    }
  }

  const unrouted = () =>
    routeList.filter((edge) => !isDirectRoute(edge) && !(routes.get(edge.id)?.length))

  const ripUpVictimsFor = (edge: ValidEdge) => {
    const { sX, sY, tX, tY } = endpoint(edge)
    return [...routeList]
      .filter((o) => o.id !== edge.id && !isDirectRoute(o) && (routes.get(o.id)?.length ?? 0) > 0)
      .sort((a, b) => {
        const ea = endpoint(a)
        const eb = endpoint(b)
        const da = Math.abs(ea.sX - sX) + Math.abs(ea.sY - sY) + Math.abs(ea.tX - tX) + Math.abs(ea.tY - tY)
        const db = Math.abs(eb.sX - sX) + Math.abs(eb.sY - sY) + Math.abs(eb.tX - tX) + Math.abs(eb.tY - tY)
        return da - db
      })
      .slice(0, Math.min(24, routeList.length))
  }

  for (let pass = 0; pass < 2 && unrouted().length; pass += 1) {
    for (const e of [...unrouted()]) {
      rebuildTracks(e.id)
      if (pickAndCommit(e, true)) continue

      for (const victim of ripUpVictimsFor(e)) {
        removeSegments(victim.id, usedH, usedV)
        routes.set(victim.id, [])
        rebuildTracks(e.id)
        if (pickAndCommit(e, true)) {
          pickAndCommit(victim, false)
          break
        }
        pickAndCommit(victim, false)
      }
    }
    rebuildTracks()
  }

  rebuildTracks()

  return routes
}

export async function layoutGraph(nodes: GraphFlowNode[], edges: RoutedStepEdge[]): Promise<LaidOutGraph> {
  const ids = new Set(nodes.map((n) => n.id))
  const validEdges = edges.filter(
    (e): e is ValidEdge => ids.has(e.source) && ids.has(e.target) && e.source !== e.target,
  )

  const deptOrder = sortDepartments(nodes.map((n) => departmentKey(n)))
  const { dagEdges, backEdgeIds } = breakCycles(nodes, validEdges, deptOrder)
  const rank = assignRanks(dagEdges, nodes)
  const { positions, horizCorridors, colStep, maxNodeWidth } = layoutLanes(
    nodes,
    dagEdges,
    backEdgeIds,
    rank,
    validEdges,
  )
  const slots = computeSlots(nodes, validEdges, positions)
  const routes = routeEdges(
    nodes,
    validEdges,
    positions,
    rank,
    backEdgeIds,
    horizCorridors,
    colStep,
    maxNodeWidth,
    slots,
  )

  return {
    nodes: nodes.map((node) => {
      const pos = positions.get(node.id)
      if (!pos) return node
      return { ...node, position: { x: pos.x, y: pos.y } }
    }),
    edges: edges.map((edge) => {
      const slotInfo = slots.get(edge.id)
      const points = routes.get(edge.id) ?? []
      return {
        ...edge,
        data: {
          ...edge.data,
          ...slotInfo,
          points,
        },
      }
    }),
  }
}