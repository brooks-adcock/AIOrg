import { Loader2Icon } from 'lucide-react'
import type { ReactNode, RefObject } from 'react'

import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { cn } from '@/lib/utils'

import { QuickActionCard } from './chat-cards'
import { SimpleMarkdown } from './chat-markdown'
import type {
  ChatMessage,
  ChatSidebarProps,
  ChatUiEffects,
  LiveToolCall,
  UiCard,
} from './chat-types'
import { ThinkingDisclosure } from './thinking-disclosure'

const EMPTY_PROMPTS = [
  'Summarize our org graph and flag stale nodes.',
  'What accounts are at revenue risk this quarter?',
  'Draft a new guidance context for onboarding SDRs.',
  'Show pipeline forecast highlights from reports.',
] as const

function MessageBubble({
  role,
  children,
}: {
  role: 'user' | 'assistant'
  children: ReactNode
}) {
  const isUser = role === 'user'
  return (
    <div
      className={cn(
        'rounded-lg border px-3 py-2',
        isUser
          ? 'ml-6 border-border bg-muted/50'
          : 'mr-2 border-transparent bg-transparent pl-0',
      )}
    >
      {children}
    </div>
  )
}

export function ChatMessageList({
  messages,
  streaming,
  streamingText,
  thinkingSteps,
  streamingTools,
  streamingCards,
  chatError,
  activeThreadId,
  scrollAnchorRef,
  onPromptSelect,
  onUiEffects,
  onOpenNode,
  onCardUpdated,
}: {
  messages: ChatMessage[]
  streaming: boolean
  streamingText: string
  thinkingSteps: Array<{ text: string }>
  streamingTools: LiveToolCall[]
  streamingCards: UiCard[]
  chatError: string | null
  activeThreadId: string | null
  scrollAnchorRef: RefObject<HTMLDivElement | null>
  onPromptSelect: (prompt: string) => void
  onUiEffects: (effects: ChatUiEffects) => void
  onOpenNode?: ChatSidebarProps['onOpenNode']
  onCardUpdated: (messageId: string, cardId: string, next: UiCard) => void
}) {
  const showEmptyState = messages.length === 0 && !streaming

  return (
    <ScrollArea className="min-h-0 flex-1">
      <div className="space-y-4 px-3 py-3">
        {showEmptyState ? (
          <div className="space-y-3 pt-6">
            <p className="text-center text-sm text-muted-foreground">
              Ask about your org, request changes, or explore CRM and reports.
            </p>
            <div className="flex flex-col gap-2">
              {EMPTY_PROMPTS.map((prompt) => (
                <Button
                  key={prompt}
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-auto whitespace-normal px-3 py-2 text-left text-xs font-normal"
                  onClick={() => onPromptSelect(prompt)}
                >
                  {prompt}
                </Button>
              ))}
            </div>
          </div>
        ) : null}

        {messages.map((msg) => (
          <MessageBubble key={msg.id} role={msg.role}>
            {msg.role === 'assistant' ? (
              <>
                <ThinkingDisclosure
                  thinkingSteps={msg.thinking_steps ?? []}
                  toolCalls={msg.tool_calls ?? []}
                  streaming={false}
                  hasAnswerText={Boolean(msg.content?.trim())}
                />
                {msg.content ? <SimpleMarkdown text={msg.content} /> : null}
                {(msg.ui_cards ?? []).map((card) => (
                  <div key={card.id} className="mt-2">
                    <QuickActionCard
                      card={card}
                      messageId={msg.id}
                      threadId={activeThreadId ?? ''}
                      onUiEffects={onUiEffects}
                      onOpenNode={onOpenNode}
                      onCardUpdated={(cardId, next) => onCardUpdated(msg.id, cardId, next)}
                    />
                  </div>
                ))}
              </>
            ) : (
              <p className="whitespace-pre-wrap text-sm">{msg.content}</p>
            )}
          </MessageBubble>
        ))}

        {streaming ? (
          <MessageBubble role="assistant">
            <ThinkingDisclosure
              thinkingSteps={thinkingSteps}
              liveTools={streamingTools}
              streaming
              hasAnswerText={streamingText.length > 0}
            />
            {streamingText ? <SimpleMarkdown text={streamingText} /> : null}
            {streamingCards.map((card) => (
              <div key={card.id} className="mt-2">
                <QuickActionCard
                  card={card}
                  messageId={null}
                  threadId={activeThreadId ?? ''}
                  onUiEffects={onUiEffects}
                  onOpenNode={onOpenNode}
                  onCardUpdated={() => {}}
                />
              </div>
            ))}
            {!streamingText ? (
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <Loader2Icon className="size-3 animate-spin" />
                Working…
              </div>
            ) : null}
          </MessageBubble>
        ) : null}

        {chatError ? (
          <div
            role="alert"
            data-testid="chat-error"
            className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-foreground"
          >
            {chatError}
          </div>
        ) : null}

        <div ref={scrollAnchorRef} />
      </div>
    </ScrollArea>
  )
}