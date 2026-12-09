// The org graph that spans the whole company: inbound connectors → raw calls →
// department agents → distilled knowledge → PRDs → outbound connectors.
// Mirrors the data model's node kinds (contexts.node_kind + executor_kind) and
// the worked example in docs/prd/early_thoughts.md.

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
  { id: 'gong', label: 'Gong', kind: 'connector', x: 70, y: 185 },
  { id: 'meet', label: 'Meet', kind: 'connector', x: 70, y: 365 },

  { id: 'prospect', label: 'Prospect calls', kind: 'document', x: 255, y: 90 },
  { id: 'customer', label: 'Customer calls', kind: 'document', x: 255, y: 255 },
  { id: 'internal', label: 'Team meetings', kind: 'document', x: 255, y: 420 },

  { id: 'researcher', label: 'Product Researcher', kind: 'agent-llm', x: 470, y: 120 },
  { id: 'cx', label: 'CX Evangelist', kind: 'agent-llm', x: 470, y: 300 },
  { id: 'sdr', label: 'Inbound SDR', kind: 'agent-specialist', x: 470, y: 470, live: true },

  { id: 'gaps', label: 'Product gaps', kind: 'collection', x: 685, y: 150 },
  { id: 'pains', label: 'Customer pains', kind: 'collection', x: 685, y: 330 },

  { id: 'pm', label: 'Product Manager', kind: 'agent-llm', x: 875, y: 175 },

  { id: 'prds', label: 'PRDs', kind: 'document', x: 1050, y: 120 },
  { id: 'jira', label: 'Jira', kind: 'connector', x: 1050, y: 345 },
]

export const EDGES: GraphEdge[] = [
  { from: 'gong', to: 'prospect' },
  { from: 'gong', to: 'customer' },
  { from: 'meet', to: 'internal' },

  { from: 'prospect', to: 'researcher', pulse: true },
  { from: 'customer', to: 'researcher' },
  { from: 'customer', to: 'cx' },
  { from: 'internal', to: 'cx' },

  { from: 'researcher', to: 'gaps', pulse: true },
  { from: 'cx', to: 'pains' },

  { from: 'gaps', to: 'pm', pulse: true },
  { from: 'pains', to: 'pm' },
  { from: 'gaps', to: 'sdr' }, // the company's own knowledge enables the SDR

  { from: 'pm', to: 'prds', pulse: true },
  { from: 'prds', to: 'jira' }, // stories mirror out to Jira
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
  'agent-specialist': 'Live specialist',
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
