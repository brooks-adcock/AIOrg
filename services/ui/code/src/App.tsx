import { useEffect, useState } from 'react'

import { AppShell, type AppView } from '@/components/app-shell'
import { UsersAccessView } from '@/components/access/users-access-view'
import { AccountsView } from '@/components/crm/accounts-view'
import { ReportsView } from '@/components/reports/reports-view'
import { ConnectionSecretsView } from '@/components/secrets/connection-secrets-view'
import { ContextExpandDialog } from '@/components/graph/context-expand-dialog'
import type { GraphFlowNode } from '@/components/graph/graph-node'
import { NodeDrawer, type SelectedGraphNode } from '@/components/graph/node-drawer'
import { OrgGraph } from '@/components/graph/org-graph'
import type { NodeKind } from '@/lib/graph-types'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

type RbacMeResponse = {
  is_admin: boolean
  can_manage_secrets: boolean
}

function nodeTypeFromFlow(node: GraphFlowNode): 'agent' | 'context' {
  if (node.data.nodeType === 'agent' || node.data.nodeType === 'context') {
    return node.data.nodeType
  }
  if (
    node.data.kind === 'document' ||
    node.data.kind === 'guidance' ||
    node.data.kind === 'collection'
  ) {
    return 'context'
  }
  return 'agent'
}

function selectedNodeFromFlow(node: GraphFlowNode): SelectedGraphNode {
  return {
    id: node.id,
    nodeType: nodeTypeFromFlow(node),
    kind: node.data.kind as NodeKind,
    title: node.data.title,
    slug: node.data.slug,
  }
}

export default function App() {
  const [activeView, setActiveView] = useState<AppView>('map')
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [selectedNode, setSelectedNode] = useState<SelectedGraphNode | null>(null)
  const [expandOpen, setExpandOpen] = useState(false)
  const [expandContextId, setExpandContextId] = useState<string | null>(null)
  const [isAdmin, setIsAdmin] = useState(true)
  const [canManageSecrets, setCanManageSecrets] = useState(true)

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const res = await fetch(`${apiBase}/v1/rbac/me`)
        if (!res.ok || cancelled) return
        const data = (await res.json()) as RbacMeResponse
        if (cancelled) return
        setIsAdmin(data.is_admin)
        setCanManageSecrets(data.can_manage_secrets)
      } catch {
        // Keep permissive defaults while API is unavailable.
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  function onSelectNode(node: GraphFlowNode) {
    setSelectedNode(selectedNodeFromFlow(node))
    setDrawerOpen(true)
  }

  function onNodeCreated(selected: SelectedGraphNode) {
    setSelectedNode(selected)
    setDrawerOpen(true)
  }

  function onExpandContext(contextId: string) {
    setExpandContextId(contextId)
    setExpandOpen(true)
  }

  function renderView() {
    switch (activeView) {
      case 'map':
        return (
          <>
            <OrgGraph onSelectNode={onSelectNode} onNodeCreated={onNodeCreated} />
            <NodeDrawer
              open={drawerOpen}
              onOpenChange={setDrawerOpen}
              selectedNode={selectedNode}
              onExpandContext={onExpandContext}
              onSelectNodeById={setSelectedNode}
            />
            <ContextExpandDialog
              open={expandOpen}
              onOpenChange={setExpandOpen}
              contextId={expandContextId}
            />
          </>
        )
      case 'secrets':
        return <ConnectionSecretsView />
      case 'crm':
        return <AccountsView />
      case 'reports':
        return <ReportsView />
      case 'access':
        return <UsersAccessView />
    }
  }

  return (
    <AppShell
      activeView={activeView}
      onSelectView={setActiveView}
      canManageSecrets={canManageSecrets}
      isAdmin={isAdmin}
    >
      {renderView()}
    </AppShell>
  )
}