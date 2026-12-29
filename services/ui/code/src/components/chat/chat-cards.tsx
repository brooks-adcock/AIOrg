import { useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'

import { confirmChatDraft } from './chat-api'
import type {
  ChatSidebarProps,
  ChatUiEffects,
  EntityLinkCard,
  SmeDraftReviewCard,
  UiCard,
} from './chat-types'

function resolveSmeOpenNode(card: SmeDraftReviewCard): {
  id: string
  nodeType: 'agent' | 'context'
  title?: string
} | null {
  const args = card.arguments ?? {}
  const agentId = args.agent_id
  const contextId = args.context_id
  const committedId = card.commit_result?.result?.id

  if (typeof agentId === 'string' && agentId) {
    return { id: agentId, nodeType: 'agent', title: card.title }
  }
  if (typeof contextId === 'string' && contextId) {
    return { id: contextId, nodeType: 'context', title: card.title }
  }
  if (typeof committedId === 'string' && committedId) {
    const nodeType: 'agent' | 'context' =
      card.tool === 'mutate_agent' ? 'agent' : 'context'
    return { id: committedId, nodeType, title: card.title }
  }
  return null
}

export function QuickActionCard({
  card,
  messageId,
  threadId,
  onUiEffects,
  onOpenNode,
  onCardUpdated,
}: {
  card: UiCard
  messageId: string | null
  threadId: string
  onUiEffects: (effects: ChatUiEffects) => void
  onOpenNode?: ChatSidebarProps['onOpenNode']
  onCardUpdated: (cardId: string, next: UiCard) => void
}) {
  const [busy, setBusy] = useState(false)
  const [confirmError, setConfirmError] = useState<string | null>(null)

  if (card.kind === 'entity_link') {
    const link = card as EntityLinkCard
    return (
      <Card className="border-border bg-card py-3 shadow-none">
        <CardContent className="flex items-center justify-between gap-2 px-3">
          <span className="truncate text-sm font-medium">{link.title ?? 'Entity'}</span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() =>
              onOpenNode?.({
                id: link.node_id,
                nodeType: link.node_type,
                title: link.title,
              })
            }
          >
            Open in Drawer
          </Button>
        </CardContent>
      </Card>
    )
  }

  if (card.kind !== 'sme_draft_review') return null

  const sme = card as SmeDraftReviewCard
  const assessment = (sme.assessment ?? 'worried').toLowerCase()
  const status = sme.status ?? 'pending'
  const openNode = resolveSmeOpenNode(sme)
  const canConfirm = Boolean(messageId && threadId) && !busy

  async function confirm(decision: 'force' | 'cancel') {
    if (!messageId || !threadId) return
    setBusy(true)
    setConfirmError(null)
    try {
      const data = await confirmChatDraft(threadId, {
        message_id: messageId,
        card_id: sme.id,
        decision,
      })
      if (data.card) {
        onCardUpdated(sme.id, data.card)
      }
      if (data.ui_effects) {
        onUiEffects(data.ui_effects)
      }
    } catch (err) {
      setConfirmError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card className="border-border bg-card py-3 shadow-none">
      <CardHeader className="gap-2 px-3 pb-2">
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle className="text-sm">{sme.title ?? 'SME review'}</CardTitle>
          <Badge variant={assessment === 'terrified' ? 'destructive' : 'secondary'}>
            {assessment}
          </Badge>
          <Badge variant="outline">
            {status === 'pending'
              ? 'Pending'
              : status === 'committed'
                ? 'Committed'
                : 'Cancelled'}
          </Badge>
        </div>
        {sme.tool ? (
          <p className="text-xs text-muted-foreground">Tool: {sme.tool}</p>
        ) : null}
      </CardHeader>
      <CardContent className="space-y-3 px-3">
        {sme.advice ? (
          <p className="text-sm text-muted-foreground">{sme.advice}</p>
        ) : null}
        {confirmError ? (
          <p role="alert" className="text-xs text-destructive">
            {confirmError}
          </p>
        ) : null}
        <div className="flex flex-wrap gap-2">
          {status === 'pending' ? (
            <>
              <Button
                type="button"
                size="sm"
                variant="destructive"
                disabled={!canConfirm}
                onClick={() => void confirm('force')}
              >
                Commit Anyway (Force)
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!canConfirm}
                onClick={() => void confirm('cancel')}
              >
                Cancel
              </Button>
            </>
          ) : null}
          {openNode ? (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              onClick={() => onOpenNode?.(openNode)}
            >
              Open in Drawer
            </Button>
          ) : null}
        </div>
      </CardContent>
    </Card>
  )
}
