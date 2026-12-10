import { useState } from 'react'

import { AppShell } from '@/components/app-shell'
import { OrgGraph } from '@/components/graph/org-graph'
import type { GraphFlowNode } from '@/components/graph/graph-node'
import { SdrInspector } from '@/components/graph/sdr-inspector'

// Dogfood agent id is resolved at runtime via /v1/seed/dogfood when unknown.
const DOGFOOD_AGENT_HINT = 'inbound-sdr'

export default function App() {
  const [inspectorOpen, setInspectorOpen] = useState(false)
  const [agentId, setAgentId] = useState<string | null>(null)

  async function onSelectNode(node: GraphFlowNode) {
    if (node.data.slug !== 'inbound-sdr') return
    setInspectorOpen(true)
    if (agentId) return
    setAgentId(node.id)
    void DOGFOOD_AGENT_HINT
  }

  return (
    <AppShell>
      <OrgGraph onSelectNode={onSelectNode} />
      <SdrInspector open={inspectorOpen} onOpenChange={setInspectorOpen} agentId={agentId} />
    </AppShell>
  )
}
