// The org graph as one closed loop that spans the whole company: calls → raw
// call records → department agents → distilled knowledge → PRDs → engineering →
// documentation → the live SDR, whose own calls re-enter the org and close the
// cycle. Mirrors the data model's node kinds (contexts.node_kind +
// executor_kind) and the worked example in docs/prd/early_thoughts.md.

export type NodeKind =
  | 'connector'
  | 'document'
  | 'collection'
  | 'agent-llm'
  | 'agent-specialist'

export interface GraphNode {
  id: string
  label: string
  kind: NodeKind
  x: number
  y: number
  /** Marks the Inbound SDR node that the live embed below is wired to. */
  live?: boolean
}

export interface GraphEdge {
  from: string
  to: string
  /** Render a travelling pulse along this edge (reserve for the spine). */
  pulse?: boolean
}

export const VIEWBOX = { w: 1120, h: 540 }

export const NODES: GraphNode[] = [
  { id: 'calls', label: 'Calls', kind: 'connector', x: 110, y: 360 },

  { id: 'prospect', label: 'Prospect calls', kind: 'document', x: 255, y: 110 },
  { id: 'customer', label: 'Customer calls', kind: 'document', x: 255, y: 300 },

  { id: 'researcher', label: 'Product Researcher', kind: 'agent-llm', x: 470, y: 110 },
  { id: 'cx', label: 'CX Evangelist', kind: 'agent-llm', x: 470, y: 300 },

  { id: 'gaps', label: 'Product gaps', kind: 'collection', x: 685, y: 150 },
  { id: 'pains', label: 'Customer pains', kind: 'collection', x: 685, y: 330 },

  { id: 'pm', label: 'Product Manager', kind: 'agent-llm', x: 875, y: 220 },

  { id: 'prds', label: 'PRDs', kind: 'document', x: 1050, y: 150 },
  { id: 'engineering', label: 'Engineering', kind: 'connector', x: 1050, y: 380 },

  { id: 'documentation', label: 'Documentation', kind: 'document', x: 720, y: 470 },

  { id: 'sdr', label: 'Inbound SDR', kind: 'agent-specialist', x: 470, y: 475, live: true },
]

export const EDGES: GraphEdge[] = [
  // Outer ring: one continuous current flows all the way around the company.
  { from: 'calls', to: 'prospect', pulse: true },
  { from: 'prospect', to: 'researcher', pulse: true },
  { from: 'researcher', to: 'gaps', pulse: true },
  { from: 'gaps', to: 'pm', pulse: true },
  { from: 'pm', to: 'prds', pulse: true },
  { from: 'prds', to: 'engineering', pulse: true }, // PRDs hand off to engineering
  { from: 'engineering', to: 'documentation', pulse: true }, // shipped work updates the docs
  { from: 'documentation', to: 'sdr', pulse: true }, // current product knowledge feeds the live SDR
  { from: 'sdr', to: 'calls', pulse: true }, // the SDR's own calls re-enter the org — loop closed

  // Inner tributaries: the customer / CX lane feeds the same ring.
  { from: 'calls', to: 'customer' },
  { from: 'customer', to: 'researcher' },
  { from: 'customer', to: 'cx' },
  { from: 'cx', to: 'pains' },
  { from: 'pains', to: 'pm' },
]

export const KIND_COLOR: Record<NodeKind, string> = {
  connector: 'var(--node-connector)',
  document: 'var(--node-document)',
  collection: 'var(--node-collection)',
  'agent-llm': 'var(--node-agent-llm)',
  'agent-specialist': 'var(--node-agent-specialist)',
}

export const KIND_LABEL: Record<NodeKind, string> = {
  connector: 'Integration',
  document: 'Call & document',
  collection: 'Knowledge',
  'agent-llm': 'Virtual employee',
  'agent-specialist': 'Specialist AI',
}

/** Legend order, matching the flow left-to-right through the company. */
export const LEGEND: NodeKind[] = [
  'connector',
  'document',
  'agent-llm',
  'collection',
  'agent-specialist',
]

const byId = new Map(NODES.map((n) => [n.id, n]))

export function edgePath(from: string, to: string): string {
  const a = byId.get(from)
  const b = byId.get(to)
  if (!a || !b) return ''
  const mx = (a.x + b.x) / 2
  return `M${a.x},${a.y} C${mx},${a.y} ${mx},${b.y} ${b.x},${b.y}`
}

export function nodeColor(id: string): string {
  const n = byId.get(id)
  return n ? KIND_COLOR[n.kind] : 'var(--brand)'
}
