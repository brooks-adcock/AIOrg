/**
 * Domain vocabulary for the org graph, mirroring the data model in
 * docs/architecture/data_architecture.md. Keep these in sync with the schema:
 * changing a status here without a token in src/index.css will fail the
 * token lint.
 *
 * NOTE: class maps below hold COMPLETE class literals (e.g. 'bg-status-running'),
 * never fragments. Tailwind's scanner only sees whole strings, so never build a
 * class with `bg-${x}` — add the full literal to a map here instead.
 */

export type NodeKind = 'document' | 'guidance' | 'collection' | 'agent-llm' | 'agent-specialist' | 'connector'

export type PermissionLevel = 'minimum' | 'view' | 'edit' | 'admin'

export type CollectionMode = 'append_only' | 'keyed'

export type RunStatus =
  | 'off'
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'skipped'
  | 'failed'
  | 'blocked'

export type GraphDisplayMode = 'node_type' | 'status'

export const GRAPH_DISPLAY_MODE_LABEL: Record<GraphDisplayMode, string> = {
  node_type: 'Color by Node Type',
  status: 'Color by Status',
}

export const GRAPH_DISPLAY_MODE_SHORT_LABEL: Record<GraphDisplayMode, string> = {
  node_type: 'Node Type',
  status: 'Status',
}

export const GRAPH_DISPLAY_MODE_HINT: Record<GraphDisplayMode, string> = {
  node_type: 'Construction',
  status: 'Monitoring',
}

export type StatusHighlightState = 'off' | 'on' | 'active' | 'neutral'

export const STATUS_HIGHLIGHT_CLASS: Record<
  StatusHighlightState,
  { card: string; iconWrap: string; label: string }
> = {
  off: {
    card: 'border-status-off/50 bg-muted/40 opacity-50',
    iconWrap: 'bg-muted text-muted-foreground',
    label: 'text-muted-foreground',
  },
  on: {
    card: 'border-status-succeeded/70 bg-card',
    iconWrap: 'bg-status-succeeded/15 text-status-succeeded',
    label: 'text-status-succeeded',
  },
  active: {
    card: 'border-status-running ring-2 ring-status-running/40 motion-safe:animate-pulse bg-card',
    iconWrap: 'bg-status-running/15 text-status-running',
    label: 'text-status-running',
  },
  neutral: {
    card: 'border-border bg-card/80',
    iconWrap: 'bg-muted text-muted-foreground',
    label: 'text-muted-foreground',
  },
}

export function resolveStatusHighlightState(
  data: Pick<GraphNodeData, 'kind' | 'nodeType' | 'isEnabled' | 'status'>,
): StatusHighlightState {
  if (data.isEnabled === false || data.status === 'off') {
    return 'off'
  }
  if (
    data.nodeType === 'context' ||
    data.kind === 'document' ||
    data.kind === 'guidance' ||
    data.kind === 'collection'
  ) {
    return 'neutral'
  }
  if (data.status === 'running') {
    return 'active'
  }
  return 'on'
}

export const NODE_KIND_LABEL: Record<NodeKind, string> = {
  document: 'Document',
  guidance: 'Guidance',
  collection: 'Collection',
  'agent-llm': 'Agent',
  'agent-specialist': 'Specialist Agent',
  connector: 'Connector',
}

/** Complete class literals per node kind, keyed to the --node-* tokens. */
export const NODE_KIND_CLASS: Record<NodeKind, { border: string; text: string; dot: string }> = {
  document: { border: 'border-node-document/60', text: 'text-node-document', dot: 'bg-node-document' },
  guidance: { border: 'border-node-guidance/60', text: 'text-node-guidance', dot: 'bg-node-guidance' },
  collection: { border: 'border-node-collection/60', text: 'text-node-collection', dot: 'bg-node-collection' },
  'agent-llm': { border: 'border-node-agent-llm/60', text: 'text-node-agent-llm', dot: 'bg-node-agent-llm' },
  'agent-specialist': {
    border: 'border-node-agent-specialist/60',
    text: 'text-node-agent-specialist',
    dot: 'bg-node-agent-specialist',
  },
  connector: { border: 'border-node-connector/60', text: 'text-node-connector', dot: 'bg-node-connector' },
}

export const STATUS_LABEL: Record<RunStatus, string> = {
  off: 'Off',
  pending: 'Pending',
  running: 'Running',
  succeeded: 'Succeeded',
  skipped: 'Skipped (no-op)',
  failed: 'Failed',
  blocked: 'Blocked upstream',
}

/** Complete class literals per run status, keyed to the --status-* tokens. */
export const STATUS_DOT: Record<RunStatus, string> = {
  off: 'bg-status-off',
  pending: 'bg-status-pending',
  running: 'bg-status-running',
  succeeded: 'bg-status-succeeded',
  skipped: 'bg-status-skipped',
  failed: 'bg-status-failed',
  blocked: 'bg-status-blocked',
}

export const DEPARTMENT_ORDER = [
  'sales',
  'marketing',
  'cx',
  'product',
  'engineering',
  'operations',
] as const

export const DEPARTMENT_LABEL: Record<string, string> = {
  sales: 'Sales',
  marketing: 'Marketing',
  cx: 'CX',
  product: 'Product',
  engineering: 'Engineering',
  operations: 'Operations',
  unassigned: 'Unassigned',
}

const DEPARTMENT_ORDER_INDEX = new Map<string, number>(
  DEPARTMENT_ORDER.map((key, index) => [key, index]),
)

export function departmentLabel(department?: string): string {
  if (department === undefined || department.trim() === '') {
    return 'Unassigned'
  }
  const key = department.trim().toLowerCase()
  if (key in DEPARTMENT_LABEL) {
    return DEPARTMENT_LABEL[key]
  }
  const titled = department
    .trim()
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1).toLowerCase())
    .join(' ')
  return titled || 'Unassigned'
}

export function sortDepartments(departments: Iterable<string>): string[] {
  const unique = [...new Set(departments)]
  const rest = unique.filter((d) => d !== 'unassigned')
  const hasUnassigned = unique.includes('unassigned')

  rest.sort((a, b) => {
    const ia = DEPARTMENT_ORDER_INDEX.get(a)
    const ib = DEPARTMENT_ORDER_INDEX.get(b)
    const aKnown = ia !== undefined
    const bKnown = ib !== undefined
    if (aKnown && bKnown) {
      return ia - ib
    }
    if (aKnown) {
      return -1
    }
    if (bKnown) {
      return 1
    }
    return a.localeCompare(b)
  })

  if (hasUnassigned) {
    rest.push('unassigned')
  }
  return rest
}

export interface GraphNodeData {
  kind: NodeKind
  title: string
  subtitle?: string
  status?: RunStatus
  schemaRef?: string
  department?: string
  nodeType?: 'context' | 'agent'
  slug?: string
  description?: string
  isEnabled?: boolean
  path?: string
  connectorType?: string
  openFlagCount?: number
  collectionMode?: CollectionMode | null
  effectivePermission?: PermissionLevel
  displayMode?: GraphDisplayMode
  [key: string]: unknown
}

export function isSupervisorAgent(agent: {
  slug?: string | null
  handler_ref?: string | null
}): boolean {
  return (
    agent.slug === 'agent-supervisor' ||
    agent.handler_ref === 'specialist.agent_supervisor'
  )
}
