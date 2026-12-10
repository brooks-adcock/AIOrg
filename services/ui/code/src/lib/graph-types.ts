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

export type RunStatus =
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'skipped'
  | 'failed'
  | 'blocked'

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
  pending: 'Pending',
  running: 'Running',
  succeeded: 'Succeeded',
  skipped: 'Skipped (no-op)',
  failed: 'Failed',
  blocked: 'Blocked upstream',
}

/** Complete class literals per run status, keyed to the --status-* tokens. */
export const STATUS_DOT: Record<RunStatus, string> = {
  pending: 'bg-status-pending',
  running: 'bg-status-running',
  succeeded: 'bg-status-succeeded',
  skipped: 'bg-status-skipped',
  failed: 'bg-status-failed',
  blocked: 'bg-status-blocked',
}

export interface GraphNodeData {
  kind: NodeKind
  title: string
  subtitle?: string
  status?: RunStatus
  schemaRef?: string
  [key: string]: unknown
}
