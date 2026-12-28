import { useCallback, useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { OAuthConsentDialog } from '@/components/access/oauth-consent-dialog'
import { AppShell, type AppView } from '@/components/app-shell'
import { ChatSidebar, type ChatUiEffects } from '@/components/chat/chat-sidebar'
import { UsersAccessView } from '@/components/access/users-access-view'
import { AccountsView } from '@/components/crm/accounts-view'
import { UsageBillingView } from '@/components/billing/usage-billing-view'
import { ReportsView } from '@/components/reports/reports-view'
import { RedFlagsView } from '@/components/flags/red-flags-view'
import { ConnectionSecretsView } from '@/components/secrets/connection-secrets-view'
import { ContextExpandDialog } from '@/components/graph/context-expand-dialog'
import type { GraphFlowNode } from '@/components/graph/graph-node'
import { NodeDrawer, type SelectedGraphNode } from '@/components/graph/node-drawer'
import { OrgGraph } from '@/components/graph/org-graph'
import { useAuth } from '@/lib/auth'
import type { NodeKind } from '@/lib/graph-types'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

type RbacMeResponse = {
  is_admin: boolean
  is_tenant_admin?: boolean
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
    department: node.data.department,
  }
}

function initialAppView(): AppView {
  if (typeof window !== 'undefined' && window.location.pathname.startsWith('/billing')) {
    return 'billing'
  }
  return 'map'
}

export default function App() {
  const queryClient = useQueryClient()
  const { authRevision, activeTenantSlug } = useAuth()
  const [activeView, setActiveView] = useState<AppView>(initialAppView)

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const checkout = params.get('checkout')
    const setup = params.get('setup')
    if (!checkout && !setup) return

    if (checkout === 'success') {
      toast.success('Stripe checkout completed. Token balance will refresh shortly.')
      void queryClient.invalidateQueries({ queryKey: ['billing'] })
    } else if (checkout === 'cancel') {
      toast.info('Stripe checkout was cancelled.')
    }

    if (setup === 'success') {
      toast.success('Payment method saved.')
      void queryClient.invalidateQueries({ queryKey: ['billing'] })
    } else if (setup === 'cancel') {
      toast.info('Card setup was cancelled.')
    }

    window.history.replaceState({}, '', window.location.pathname === '/billing' ? '/billing' : '/')
  }, [queryClient])
  const [chatOpen, setChatOpen] = useState(false)
  const [drawerRefreshNonce, setDrawerRefreshNonce] = useState(0)
  const [focusNodeRequest, setFocusNodeRequest] = useState<{ id: string; nonce: number } | null>(
    null,
  )
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [selectedNode, setSelectedNode] = useState<SelectedGraphNode | null>(null)
  const [drawerHistory, setDrawerHistory] = useState<SelectedGraphNode[]>([])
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
        setIsAdmin(Boolean(data.is_admin ?? data.is_tenant_admin))
        setCanManageSecrets(Boolean(data.can_manage_secrets))
      } catch {
        // Keep permissive defaults while API is unavailable.
      }
    })()
    return () => {
      cancelled = true
    }
  }, [authRevision, activeTenantSlug])

  useEffect(() => {
    setDrawerOpen(false)
    setSelectedNode(null)
    setDrawerHistory([])
  }, [activeTenantSlug])

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'j') {
        e.preventDefault()
        setChatOpen((prev) => !prev)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  const handleChatUiEffects = useCallback(
    (effects: ChatUiEffects) => {
      const keys = effects.invalidate_keys
      if (!keys?.length) return

      for (const key of keys) {
        switch (key) {
          case 'flags':
            void queryClient.invalidateQueries({ queryKey: ['flags'] })
            break
          case 'graph':
          case 'agents':
          case 'contexts':
            void queryClient.invalidateQueries({ queryKey: ['graph'] })
            void queryClient.invalidateQueries({ queryKey: ['flags'] })
            break
          case 'crm':
            void queryClient.invalidateQueries({ queryKey: ['crm'] })
            break
          case 'reports':
            void queryClient.invalidateQueries({ queryKey: ['reports'] })
            break
          case 'access':
          case 'rbac':
            void queryClient.invalidateQueries({ queryKey: ['access'] })
            void queryClient.invalidateQueries({ queryKey: ['rbac'] })
            break
          case 'secrets':
            void queryClient.invalidateQueries({ queryKey: ['secrets'] })
            break
          case 'billing':
            void queryClient.invalidateQueries({ queryKey: ['billing'] })
            break
        }
      }

      void queryClient.invalidateQueries({ queryKey: ['graph'] })
      setDrawerRefreshNonce((n) => n + 1)
    },
    [queryClient],
  )

  function openNodeInDrawer(
    node: SelectedGraphNode,
    options: { history?: 'clear' | 'push' | 'preserve'; ensureMap?: boolean } = {},
  ) {
    const { history = 'clear', ensureMap = false } = options
    if (ensureMap) {
      setActiveView('map')
    }
    if (history === 'clear') {
      setDrawerHistory([])
    } else if (history === 'push' && selectedNode && selectedNode.id !== node.id) {
      setDrawerHistory((prev) => [...prev, selectedNode])
    }
    setSelectedNode(node)
    setDrawerOpen(true)
    setFocusNodeRequest((prev) => ({ id: node.id, nonce: (prev?.nonce ?? 0) + 1 }))
  }

  function handleOpenNodeFromChat(node: {
    id: string
    nodeType: 'agent' | 'context'
    title?: string
  }) {
    openNodeInDrawer(
      {
        id: node.id,
        nodeType: node.nodeType,
        kind: node.nodeType === 'agent' ? 'agent-llm' : 'document',
        title: node.title || 'Node',
      },
      { ensureMap: true },
    )
  }

  function onSelectNode(node: GraphFlowNode) {
    openNodeInDrawer(selectedNodeFromFlow(node))
  }

  function onNodeCreated(selected: SelectedGraphNode) {
    openNodeInDrawer(selected)
  }

  function handleDrawerOpenChange(nextOpen: boolean) {
    setDrawerOpen(nextOpen)
    if (!nextOpen) {
      setDrawerHistory([])
    }
  }

  function handleSelectConnectedNode(nextNode: SelectedGraphNode) {
    openNodeInDrawer(nextNode, { history: 'push' })
  }

  function handleNavigateBack() {
    const previous = drawerHistory[drawerHistory.length - 1]
    if (!previous) return
    setDrawerHistory((prev) => prev.slice(0, -1))
    openNodeInDrawer(previous, { history: 'preserve' })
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
            <OrgGraph
              onSelectNode={onSelectNode}
              onNodeCreated={onNodeCreated}
              focusNodeRequest={focusNodeRequest}
            />
            <NodeDrawer
              open={drawerOpen}
              onOpenChange={handleDrawerOpenChange}
              selectedNode={selectedNode}
              previousNode={drawerHistory[drawerHistory.length - 1] ?? null}
              onNavigateBack={handleNavigateBack}
              onExpandContext={onExpandContext}
              onSelectNodeById={handleSelectConnectedNode}
              chatOpen={chatOpen}
              refreshNonce={drawerRefreshNonce}
            />
            <ContextExpandDialog
              open={expandOpen}
              onOpenChange={setExpandOpen}
              contextId={expandContextId}
              onSaved={() => {
                void queryClient.invalidateQueries({ queryKey: ['graph'] })
                setDrawerRefreshNonce((n) => n + 1)
              }}
            />
          </>
        )
      case 'secrets':
        return <ConnectionSecretsView />
      case 'flags':
        return (
          <RedFlagsView
            onOpenNode={(node) => openNodeInDrawer(node, { ensureMap: true })}
          />
        )
      case 'crm':
        return <AccountsView />
      case 'reports':
        return <ReportsView />
      case 'access':
        return <UsersAccessView />
      case 'billing':
        return <UsageBillingView />
    }
  }

  return (
    <>
      <OAuthConsentDialog />
      <AppShell
        activeView={activeView}
        onSelectView={setActiveView}
        canManageSecrets={canManageSecrets}
        isAdmin={isAdmin}
        chatOpen={chatOpen}
        onToggleChat={() => setChatOpen((prev) => !prev)}
        rightSidebar={
          <ChatSidebar
            open={chatOpen}
            onClose={() => setChatOpen(false)}
            uiContext={{
              active_view: activeView,
              selected_node_id: selectedNode?.id ?? null,
              selected_node_type: selectedNode?.nodeType ?? null,
            }}
            onUiEffects={handleChatUiEffects}
            onOpenNode={handleOpenNodeFromChat}
            onNavigateView={(view) => {
              if (
                view === 'map' ||
                view === 'secrets' ||
                view === 'flags' ||
                view === 'crm' ||
                view === 'reports' ||
                view === 'access' ||
                view === 'billing'
              ) {
                setActiveView(view)
              }
            }}
          />
        }
      >
        {renderView()}
      </AppShell>
    </>
  )
}