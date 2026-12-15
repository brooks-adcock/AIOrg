import type { Meta, StoryObj } from '@storybook/react-vite'
import { ReactFlow, ReactFlowProvider } from '@xyflow/react'
import '@xyflow/react/dist/style.css'

import { GraphNodeCard, type GraphFlowNode } from '@/components/graph/graph-node'

const nodeTypes = { graphNode: GraphNodeCard }

/** One node kind, rendered inside a real (static) ReactFlow so handles mount. */
function NodePreview({ node }: { node: GraphFlowNode }) {
  return (
    <div className="h-48 w-72">
      <ReactFlowProvider>
        <ReactFlow
          nodes={[node]}
          edges={[]}
          nodeTypes={nodeTypes}
          fitView
          nodesDraggable={false}
          panOnDrag={false}
          zoomOnScroll={false}
          proOptions={{ hideAttribution: true }}
        />
      </ReactFlowProvider>
    </div>
  )
}

const meta = {
  title: 'Graph/GraphNode',
  component: GraphNodeCard,
  tags: ['autodocs'],
} satisfies Meta<typeof GraphNodeCard>

export default meta
// Showcase stories render a wrapper (ReactFlow context), so they don't take the
// component's own props — use the loose StoryObj rather than StoryObj<typeof meta>.
type Story = StoryObj

const base = (id: string, data: GraphFlowNode['data']): GraphFlowNode => ({
  id,
  type: 'graphNode',
  position: { x: 0, y: 0 },
  data,
})

export const Connector: Story = {
  render: () => <NodePreview node={base('c', { kind: 'connector', title: 'Notion', subtitle: 'Provides MCP Access', status: 'succeeded' })} />,
}

export const Collection: Story = {
  render: () => <NodePreview node={base('col', { kind: 'collection', title: 'Prospect Calls', subtitle: 'Transcripts of prospect and customer calls' })} />,
}

export const Agent: Story = {
  render: () => <NodePreview node={base('a', { kind: 'agent-llm', title: 'Product Researcher', subtitle: 'Finds product gaps and win/loss reasons in calls', status: 'running' })} />,
}

export const Document: Story = {
  render: () => <NodePreview node={base('d', { kind: 'document', title: 'Product Gaps', subtitle: 'Product gaps and win/loss reasons from calls' })} />,
}

export const StatusModeOff: Story = {
  render: () => (
    <NodePreview
      node={base('status-off', {
        kind: 'agent-llm',
        nodeType: 'agent',
        title: 'Disabled Agent',
        subtitle: 'Not scheduled',
        displayMode: 'status',
        isEnabled: false,
        status: 'off',
      })}
    />
  ),
}

export const StatusModeOn: Story = {
  render: () => (
    <NodePreview
      node={base('status-on', {
        kind: 'agent-llm',
        nodeType: 'agent',
        title: 'Product Researcher',
        subtitle: 'Idle between runs',
        displayMode: 'status',
        isEnabled: true,
        status: 'succeeded',
      })}
    />
  ),
}

export const StatusModeActive: Story = {
  render: () => (
    <NodePreview
      node={base('status-active', {
        kind: 'agent-llm',
        nodeType: 'agent',
        title: 'Researcher',
        subtitle: 'Run in progress',
        displayMode: 'status',
        isEnabled: true,
        status: 'running',
      })}
    />
  ),
}

export const StatusModeCollectionWithFlags: Story = {
  render: () => (
    <NodePreview
      node={base('status-col', {
        kind: 'collection',
        nodeType: 'context',
        title: 'Prospect Calls',
        subtitle: 'Transcripts of prospect and customer calls',
        displayMode: 'status',
        openFlagCount: 1,
        collectionMode: 'append_only',
      })}
    />
  ),
}
