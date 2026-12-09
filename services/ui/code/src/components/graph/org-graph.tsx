import { useCallback, useMemo, type MouseEvent } from 'react'
import {
  addEdge,
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'

import { GraphNodeCard, type GraphFlowNode } from '@/components/graph/graph-node'

const nodeTypes = { graphNode: GraphNodeCard }

export type OrgGraphProps = {
  onSelectNode?: (node: GraphFlowNode) => void
}

/**
 * Starter org graph — the shipped default from docs/prd/early_thoughts.md.
 * This is the canonical reference for the canvas: custom node type, token
 * colors, left→right DAG flow, Background/Controls/MiniMap chrome.
 */
const initialNodes: GraphFlowNode[] = [
  { id: 'enablement', type: 'graphNode', position: { x: 0, y: -200 }, data: { kind: 'document', title: 'SDR Enablement', subtitle: 'sales/sdr-enablement · mocked' } },
  { id: 'sdr', type: 'graphNode', position: { x: 300, y: -200 }, data: { kind: 'agent-specialist', title: 'Inbound SDR', subtitle: 'specialist.tavus_sdr · A/B', status: 'succeeded' } },
  { id: 'gong', type: 'graphNode', position: { x: 0, y: 40 }, data: { kind: 'connector', title: 'Gong Sync', subtitle: 'Pulls call transcripts', status: 'succeeded' } },
  { id: 'prospect', type: 'graphNode', position: { x: 300, y: -60 }, data: { kind: 'collection', title: 'Prospect Calls', subtitle: 'raw/prospect-calls' } },
  { id: 'customer', type: 'graphNode', position: { x: 300, y: 160 }, data: { kind: 'collection', title: 'Customer Calls', subtitle: 'raw/calls · customer' } },
  { id: 'researcher', type: 'graphNode', position: { x: 620, y: -60 }, data: { kind: 'agent-llm', title: 'Product Researcher', subtitle: 'Gaps, win/loss reasons', status: 'running' } },
  { id: 'cx', type: 'graphNode', position: { x: 620, y: 160 }, data: { kind: 'agent-llm', title: 'CX Evangelist', subtitle: 'Top customer pain points', status: 'pending' } },
  { id: 'gaps', type: 'graphNode', position: { x: 940, y: -60 }, data: { kind: 'document', title: 'Product Gaps', subtitle: 'research/product-gaps' } },
  { id: 'pains', type: 'graphNode', position: { x: 940, y: 160 }, data: { kind: 'document', title: 'CX Pain Points', subtitle: 'research/cx-pains' } },
  { id: 'pm', type: 'graphNode', position: { x: 1260, y: 50 }, data: { kind: 'agent-llm', title: 'Product Manager', subtitle: 'Writes PRDs', status: 'skipped' } },
  { id: 'prds', type: 'graphNode', position: { x: 1580, y: 50 }, data: { kind: 'collection', title: 'PRDs', subtitle: 'product/prds' } },
]

const initialEdges: Edge[] = [
  { id: 'e-enablement-sdr', source: 'enablement', target: 'sdr' },
  { id: 'e-sdr-prospect', source: 'sdr', target: 'prospect', animated: true },
  { id: 'e-gong-prospect', source: 'gong', target: 'prospect', animated: true },
  { id: 'e-gong-customer', source: 'gong', target: 'customer', animated: true },
  { id: 'e-prospect-researcher', source: 'prospect', target: 'researcher' },
  { id: 'e-customer-researcher', source: 'customer', target: 'researcher' },
  { id: 'e-customer-cx', source: 'customer', target: 'cx' },
  { id: 'e-researcher-gaps', source: 'researcher', target: 'gaps' },
  { id: 'e-cx-pains', source: 'cx', target: 'pains' },
  { id: 'e-gaps-pm', source: 'gaps', target: 'pm' },
  { id: 'e-pains-pm', source: 'pains', target: 'pm' },
  { id: 'e-pm-prds', source: 'pm', target: 'prds' },
]

export function OrgGraph({ onSelectNode }: OrgGraphProps) {
  const [nodes, , onNodesChange] = useNodesState(initialNodes)
  const [edges, setEdges, onEdgesChange] = useEdgesState(initialEdges)

  const onConnect = useCallback(
    (params: Connection) => setEdges((eds) => addEdge(params, eds)),
    [setEdges],
  )

  const onNodeClick = useCallback(
    (_: MouseEvent, node: GraphFlowNode) => {
      onSelectNode?.(node)
    },
    [onSelectNode],
  )

  const defaultEdgeOptions = useMemo(
    () => ({ style: { stroke: 'var(--border)', strokeWidth: 1.5 } }),
    [],
  )

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      onNodeClick={onNodeClick}
      defaultEdgeOptions={defaultEdgeOptions}
      fitView
      proOptions={{ hideAttribution: true }}
      className="bg-canvas"
    >
      <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="var(--canvas-grid)" />
      <Controls className="!rounded-md !border !border-border !bg-card !shadow-sm" showInteractive={false} />
      <MiniMap
        pannable
        zoomable
        className="!rounded-md !border !border-border !bg-card"
        maskColor="color-mix(in oklch, var(--background) 70%, transparent)"
        nodeColor="var(--muted-foreground)"
      />
    </ReactFlow>
  )
}
