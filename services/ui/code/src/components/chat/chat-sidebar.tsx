import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react'
import {
  AtSignIcon,
  HistoryIcon,
  Loader2Icon,
  PlusIcon,
  SendIcon,
  SquareIcon,
  Trash2Icon,
  XIcon,
} from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'

import {
  cancelChatTurn,
  createChatThread,
  deleteChatThread,
  fetchChatModels,
  getChatThread,
  listChatThreads,
  startChatTurn,
  subscribeChatTurnEvents,
} from './chat-api'
import { QuickActionCard } from './chat-cards'
import { SimpleMarkdown } from './chat-markdown'
import {
  DEFAULT_CHAT_MODEL,
  threadLabel,
  type ChatMessage,
  type ChatRealtimeSubscription,
  type ChatSidebarProps,
  type ChatStreamEvent,
  type ChatTurnRecord,
  type ChatUiContext,
  type ChatUiEffects,
  type LiveToolCall,
  type ReferencedThread,
  type ThreadSummary,
  type UiCard,
  type UsageSnapshot,
} from './chat-types'
import { ThinkingDisclosure } from './thinking-disclosure'

export type { ChatSidebarProps, ChatUiContext, ChatUiEffects }

const EMPTY_PROMPTS = [
  'Summarize our org graph and flag stale nodes.',
  'What accounts are at revenue risk this quarter?',
  'Draft a new guidance context for onboarding SDRs.',
  'Show pipeline forecast highlights from reports.',
] as const

function applyNavigateEffects(
  effects: ChatUiEffects,
  handlers: Pick<ChatSidebarProps, 'onNavigateView' | 'onOpenNode'>,
) {
  const nav = effects.navigate
  if (!nav) return
  if (nav.view && handlers.onNavigateView) {
    handlers.onNavigateView(nav.view)
  }
  if (nav.node_id && nav.node_type && handlers.onOpenNode) {
    handlers.onOpenNode({
      id: nav.node_id,
      nodeType: nav.node_type,
      title: nav.title,
    })
  }
}

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError'
}

export function ChatSidebar({
  open,
  onClose,
  uiContext,
  onUiEffects,
  onOpenNode,
  onNavigateView,
}: ChatSidebarProps) {
  const [threads, setThreads] = useState<ThreadSummary[]>([])
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [availableModels, setAvailableModels] = useState<string[]>([DEFAULT_CHAT_MODEL])
  const [model, setModel] = useState<string>(DEFAULT_CHAT_MODEL)
  const [input, setInput] = useState('')
  const [referencedThreads, setReferencedThreads] = useState<ReferencedThread[]>([])
  const [refPickerOpen, setRefPickerOpen] = useState(false)
  const [usage, setUsage] = useState<UsageSnapshot | null>(null)
  const [streaming, setStreaming] = useState(false)
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null)
  const [cancelling, setCancelling] = useState(false)
  const [streamingText, setStreamingText] = useState('')
  const [streamingThinking, setStreamingThinking] = useState('')
  const [streamingTools, setStreamingTools] = useState<LiveToolCall[]>([])
  const [streamingCards, setStreamingCards] = useState<UiCard[]>([])
  const [chatError, setChatError] = useState<string | null>(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const scrollAnchorRef = useRef<HTMLDivElement>(null)
  const streamAbortRef = useRef<AbortController | null>(null)

  const clearStreamingState = useCallback(() => {
    setStreaming(false)
    setActiveTurnId(null)
    setCancelling(false)
    setStreamingText('')
    setStreamingThinking('')
    setStreamingTools([])
    setStreamingCards([])
  }, [])

  const abortActiveStream = useCallback(() => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    clearStreamingState()
  }, [clearStreamingState])

  const hydrateActiveTurn = useCallback((turn: ChatTurnRecord) => {
    setStreamingText(turn.streamed_text ?? '')
    const thinking = (turn.thinking_steps ?? [])
      .map((step) => step.text ?? '')
      .filter(Boolean)
      .join('\n\n')
    setStreamingThinking(thinking)
    setStreamingTools(
      (turn.tool_calls ?? []).map((tc, index) => ({
        id: String(tc.tool_call_id ?? tc.name ?? index),
        name: tc.name,
        status: tc.ok === false ? ('error' as const) : ('done' as const),
        summary: tc.summary,
      })),
    )
    setStreamingCards(turn.ui_cards ?? [])
    if (turn.usage) {
      setUsage(turn.usage)
    }
  }, [])

  useEffect(() => {
    return () => {
      streamAbortRef.current?.abort()
      streamAbortRef.current = null
    }
  }, [])

  const saturationPct = useMemo(() => {
    if (typeof usage?.saturation_pct === 'number') return usage.saturation_pct
    const active = threads.find((t) => t.id === activeThreadId)
    if (typeof active?.saturation_pct === 'number') return active.saturation_pct
    return 0
  }, [usage, threads, activeThreadId])

  const recommendNewChat = usage?.recommend_new_chat === true || saturationPct >= 80

  const scrollToBottom = useCallback(() => {
    scrollAnchorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [])

  const handleUiEffects = useCallback(
    (effects: ChatUiEffects) => {
      onUiEffects(effects)
      applyNavigateEffects(effects, { onNavigateView, onOpenNode })
    },
    [onNavigateView, onOpenNode, onUiEffects],
  )

  const refreshThreads = useCallback(async () => {
    try {
      const next = await listChatThreads()
      setThreads(next)
    } catch (err) {
      setChatError(errorMessage(err, 'Failed to load chat threads.'))
    }
  }, [])

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    void listChatThreads(controller.signal)
      .then((next) => setThreads(next))
      .catch((err) => {
        if (!isAbortError(err)) {
          setChatError(errorMessage(err, 'Failed to load chat threads.'))
        }
      })
    void fetchChatModels(controller.signal)
      .then((models) => {
        const ids = models.map((m) => m.id).filter(Boolean)
        if (ids.length === 0) return
        setAvailableModels(ids)
        setModel((current) => (ids.includes(current) ? current : ids[0]!))
      })
      .catch(() => {
        // Keep DEFAULT_CHAT_MODEL if /v1/models fails.
      })
    return () => controller.abort()
  }, [open])

  useEffect(() => {
    scrollToBottom()
  }, [messages, streamingText, streamingThinking, streamingCards, chatError, scrollToBottom])

  const attachTurnSubscription = useCallback(
    async (
      threadId: string,
      turnId: string,
      realtime: ChatRealtimeSubscription,
      afterSeq: number,
      controller: AbortController,
    ) => {
      const handleStreamEvent = (evt: ChatStreamEvent) => {
        if (controller.signal.aborted) return
        switch (evt.type) {
          case 'thinking_delta':
            setStreamingThinking((prev) => prev + evt.text)
            break
          case 'tool_call_start': {
            const id = String(evt.tool_call_id ?? evt.name ?? '')
            const name = String(evt.name ?? 'tool')
            setStreamingTools((prev) => [
              ...prev.filter((t) => t.id !== id),
              { id, name, status: 'running' },
            ])
            break
          }
          case 'tool_call_result': {
            const id = String(evt.tool_call_id ?? evt.name ?? '')
            const ok = evt.ok !== false
            setStreamingTools((prev) =>
              prev.map((t) =>
                t.id === id
                  ? {
                      ...t,
                      status: ok ? 'done' : 'error',
                      summary: typeof evt.summary === 'string' ? evt.summary : t.summary,
                    }
                  : t,
              ),
            )
            break
          }
          case 'ui_card':
            setStreamingCards((prev) => [...prev, evt.card])
            break
          case 'text_delta':
            setStreamingText((prev) => prev + evt.text)
            break
          case 'ui_effects':
            handleUiEffects(evt.effects)
            break
          case 'usage_snapshot':
            setUsage(evt.usage)
            break
          case 'error':
            clearStreamingState()
            setChatError(
              typeof evt.detail === 'string' && evt.detail.trim()
                ? evt.detail
                : 'Chat request failed.',
            )
            break
          case 'done': {
            clearStreamingState()
            if (evt.message) {
              const assistant = evt.message
              setMessages((prev) => {
                if (prev.some((m) => m.id === assistant.id)) return prev
                return [...prev, assistant]
              })
            }
            if (evt.thread) {
              const thread = evt.thread
              setThreads((prev) => [thread, ...prev.filter((t) => t.id !== thread.id)])
              setUsage({
                saturation_pct: thread.saturation_pct,
                recommend_new_chat: thread.recommend_new_chat,
                context_tokens: thread.context_tokens,
              })
            } else {
              void refreshThreads()
            }
            setReferencedThreads([])
            break
          }
        }
      }

      try {
        await subscribeChatTurnEvents({
          threadId,
          turnId,
          realtime,
          afterSeq,
          signal: controller.signal,
          onEvent: handleStreamEvent,
        })
      } catch (err) {
        if (isAbortError(err) || controller.signal.aborted) return
        clearStreamingState()
        setChatError(errorMessage(err, 'Failed to receive chat response.'))
      } finally {
        setCancelling(false)
        if (streamAbortRef.current === controller) {
          streamAbortRef.current = null
        }
      }
    },
    [clearStreamingState, handleUiEffects, refreshThreads],
  )

  const loadThread = useCallback(
    async (threadId: string) => {
      abortActiveStream()
      setChatError(null)
      try {
        const data = await getChatThread(threadId)
        setActiveThreadId(threadId)
        setMessages(data.messages ?? [])
        if (data.model && availableModels.includes(data.model)) {
          setModel(data.model)
        }
        setUsage({
          saturation_pct: data.saturation_pct,
          recommend_new_chat: data.recommend_new_chat,
          context_tokens: data.context_tokens,
        })
        setReferencedThreads([])

        const activeTurn = data.active_turn
        if (
          activeTurn &&
          (activeTurn.status === 'queued' || activeTurn.status === 'running')
        ) {
          hydrateActiveTurn(activeTurn)
          setStreaming(true)
          setActiveTurnId(activeTurn.id)
          const controller = new AbortController()
          streamAbortRef.current = controller
          void attachTurnSubscription(
            threadId,
            activeTurn.id,
            data.realtime ?? { mode: 'sse', channel: '' },
            activeTurn.last_seq ?? 0,
            controller,
          )
        }
      } catch (err) {
        setChatError(errorMessage(err, 'Failed to load chat thread.'))
      }
    },
    [abortActiveStream, attachTurnSubscription, availableModels, hydrateActiveTurn],
  )

  const createThread = useCallback(
    async (opts?: { parent_thread_id?: string; title?: string }) => {
      const thread = await createChatThread({
        model,
        title: opts?.title,
        parent_thread_id: opts?.parent_thread_id,
      })
      setThreads((prev) => [thread, ...prev.filter((t) => t.id !== thread.id)])
      return thread
    },
    [model],
  )

  const startNewChat = useCallback(async () => {
    abortActiveStream()
    setActiveThreadId(null)
    setMessages([])
    setReferencedThreads([])
    setUsage(null)
    setInput('')
    setChatError(null)
    try {
      const thread = await createThread()
      if (!thread.id) return
      setActiveThreadId(thread.id)
      setUsage({
        saturation_pct: thread.saturation_pct,
        recommend_new_chat: thread.recommend_new_chat,
        context_tokens: thread.context_tokens,
      })
    } catch (err) {
      setChatError(errorMessage(err, 'Failed to create chat thread.'))
    }
  }, [abortActiveStream, createThread])

  const startNewChatFromSaturation = useCallback(async () => {
    if (!activeThreadId) {
      await startNewChat()
      return
    }
    abortActiveStream()
    const prevThreadId = activeThreadId
    const prev = threads.find((t) => t.id === prevThreadId)
    setActiveThreadId(null)
    setMessages([])
    setChatError(null)
    try {
      const thread = await createThread({ parent_thread_id: prevThreadId })
      if (!thread.id) return
      setActiveThreadId(thread.id)
      setReferencedThreads(prev ? [{ id: prev.id, title: threadLabel(prev) }] : [])
      setUsage({
        saturation_pct: thread.saturation_pct,
        recommend_new_chat: thread.recommend_new_chat,
        context_tokens: thread.context_tokens,
      })
    } catch (err) {
      setChatError(errorMessage(err, 'Failed to create chat thread.'))
    }
  }, [abortActiveStream, activeThreadId, createThread, startNewChat, threads])

  const deleteThread = useCallback(
    async (threadId: string) => {
      try {
        await deleteChatThread(threadId)
        setThreads((prev) => prev.filter((t) => t.id !== threadId))
        if (activeThreadId === threadId) {
          abortActiveStream()
          setActiveThreadId(null)
          setMessages([])
          setUsage(null)
          setChatError(null)
        }
        setReferencedThreads((prev) => prev.filter((t) => t.id !== threadId))
      } catch (err) {
        setChatError(errorMessage(err, 'Failed to delete chat thread.'))
      }
    },
    [abortActiveStream, activeThreadId],
  )

  const patchMessageCard = useCallback((messageId: string, cardId: string, next: UiCard) => {
    setMessages((prev) =>
      prev.map((msg) => {
        if (msg.id !== messageId) return msg
        const cards = (msg.ui_cards ?? []).map((c) => (c.id === cardId ? next : c))
        return { ...msg, ui_cards: cards }
      }),
    )
  }, [])

  const afterConfirmRefetch = useCallback(
    async (messageId: string, cardId: string, next: UiCard) => {
      patchMessageCard(messageId, cardId, next)
      if (activeThreadId) {
        await loadThread(activeThreadId)
        await refreshThreads()
      }
    },
    [activeThreadId, loadThread, patchMessageCard, refreshThreads],
  )

  const sendMessage = useCallback(async () => {
    const text = input.trim()
    if (!text || streaming) return

    const optimisticUser: ChatMessage = {
      id: `local-user-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      role: 'user',
      content: text,
    }
    const referencedIds = referencedThreads.map((t) => t.id)

    const controller = new AbortController()
    streamAbortRef.current = controller

    setChatError(null)
    setMessages((prev) => [...prev, optimisticUser])
    setInput('')
    setStreaming(true)
    setActiveTurnId(null)
    setStreamingText('')
    setStreamingThinking('')
    setStreamingTools([])
    setStreamingCards([])

    const rollbackOptimistic = () => {
      setMessages((prev) => prev.filter((m) => m.id !== optimisticUser.id))
      setInput((current) => (current.trim() ? current : text))
    }

    try {
      let threadId = activeThreadId
      if (!threadId) {
        const created = await createThread()
        if (!created.id) {
          throw new Error('Failed to create chat thread.')
        }
        if (controller.signal.aborted) return
        threadId = created.id
        setActiveThreadId(threadId)
      }

      const res = await startChatTurn(
        threadId,
        {
          message: text,
          model,
          ui_context: uiContext,
          referenced_thread_ids: referencedIds,
        },
        controller.signal,
      )

      if (controller.signal.aborted) return

      setMessages((prev) =>
        prev.map((m) => (m.id === optimisticUser.id ? res.user_message : m)),
      )
      setActiveTurnId(res.turn.id)

      await attachTurnSubscription(threadId, res.turn.id, res.realtime, 0, controller)
    } catch (err) {
      if (isAbortError(err) || controller.signal.aborted) return
      clearStreamingState()
      rollbackOptimistic()
      setChatError(errorMessage(err, 'Failed to send chat message.'))
    }
  }, [
    activeThreadId,
    attachTurnSubscription,
    clearStreamingState,
    createThread,
    input,
    model,
    referencedThreads,
    streaming,
    uiContext,
  ])

  const handleStopTurn = useCallback(async () => {
    if (!activeThreadId || !activeTurnId || cancelling) return
    setCancelling(true)
    try {
      await cancelChatTurn(activeThreadId, activeTurnId)
    } catch (err) {
      setCancelling(false)
      setChatError(errorMessage(err, 'Failed to stop chat response.'))
    }
  }, [activeThreadId, activeTurnId, cancelling])

  function onComposerKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void sendMessage()
    }
  }

  function attachReferencedThread(thread: ThreadSummary) {
    if (thread.id === activeThreadId) return
    setReferencedThreads((prev) => {
      if (prev.some((t) => t.id === thread.id)) return prev
      return [...prev, { id: thread.id, title: threadLabel(thread) }]
    })
    setRefPickerOpen(false)
  }

  function removeReferencedThread(id: string) {
    setReferencedThreads((prev) => prev.filter((t) => t.id !== id))
  }

  if (!open) return null

  const showEmptyState = messages.length === 0 && !streaming

  return (
    <aside
      data-testid="chat-sidebar"
      aria-label="AIOrg Assistant"
      className="flex h-full w-[var(--chat-sidebar-width)] shrink-0 flex-col border-l border-border bg-sidebar text-sidebar-foreground"
    >
      <header className="flex shrink-0 flex-col gap-2 border-b border-border px-3 py-2">
        <div className="flex items-center gap-1">
          <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">AIOrg Assistant</h2>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label="New chat"
            onClick={() => void startNewChat()}
          >
            <PlusIcon />
          </Button>
          <DropdownMenu open={historyOpen} onOpenChange={setHistoryOpen}>
            <DropdownMenuTrigger asChild>
              <Button type="button" variant="ghost" size="icon-sm" aria-label="Chat history">
                <HistoryIcon />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-64">
              <DropdownMenuLabel>Recent chats</DropdownMenuLabel>
              <DropdownMenuSeparator />
              {threads.length === 0 ? (
                <DropdownMenuItem disabled>No threads yet</DropdownMenuItem>
              ) : (
                threads.map((thread) => (
                  <DropdownMenuItem
                    key={thread.id}
                    className="flex items-center justify-between gap-2"
                    onSelect={(e) => {
                      e.preventDefault()
                      void loadThread(thread.id)
                    }}
                  >
                    <span
                      className={cn(
                        'truncate',
                        thread.id === activeThreadId && 'font-medium text-foreground',
                      )}
                    >
                      {threadLabel(thread)}
                    </span>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      aria-label={`Delete ${threadLabel(thread)}`}
                      onClick={(ev) => {
                        ev.stopPropagation()
                        void deleteThread(thread.id)
                      }}
                    >
                      <Trash2Icon />
                    </Button>
                  </DropdownMenuItem>
                ))
              )}
            </DropdownMenuContent>
          </DropdownMenu>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-8 max-w-28 truncate px-2 text-xs"
              >
                {model.replace('claude-', '').replace('gemini-', '')}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuRadioGroup value={model} onValueChange={setModel}>
                {availableModels.map((m) => (
                  <DropdownMenuRadioItem key={m} value={m}>
                    {m}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </DropdownMenuContent>
          </DropdownMenu>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label="Close chat"
            onClick={onClose}
          >
            <XIcon />
          </Button>
        </div>

        <div className="space-y-1">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>Context: {saturationPct}%</span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
            <div
              className={cn(
                'h-full rounded-full transition-all',
                recommendNewChat ? 'bg-destructive' : 'bg-primary',
              )}
              style={{ width: `${Math.min(100, saturationPct)}%` }}
            />
          </div>
        </div>

        {recommendNewChat ? (
          <div
            data-testid="chat-saturation-warning"
            className="rounded-md border border-destructive/40 bg-destructive/10 px-2 py-2 text-xs text-foreground"
          >
            <p className="mb-2">
              Context window usage is high. Start a new chat to keep responses reliable.
            </p>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              onClick={() => void startNewChatFromSaturation()}
            >
              Start New Chat
            </Button>
          </div>
        ) : null}
      </header>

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
                    onClick={() => setInput(prompt)}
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
                        onUiEffects={handleUiEffects}
                        onOpenNode={onOpenNode}
                        onCardUpdated={(cardId, next) => {
                          void afterConfirmRefetch(msg.id, cardId, next)
                        }}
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
                thinkingSteps={streamingThinking ? [{ text: streamingThinking }] : []}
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
                    onUiEffects={handleUiEffects}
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

      <footer className="shrink-0 border-t border-border px-3 py-2">
        {referencedThreads.length > 0 ? (
          <div className="mb-2 flex flex-wrap gap-1">
            {referencedThreads.map((ref) => (
              <Badge key={ref.id} variant="secondary" className="gap-1 pr-1 font-normal">
                @{threadLabel(ref)}
                <button
                  type="button"
                  className="rounded-sm p-0.5 hover:bg-muted"
                  aria-label={`Remove reference ${threadLabel(ref)}`}
                  onClick={() => removeReferencedThread(ref.id)}
                >
                  <XIcon className="size-3" />
                </button>
              </Badge>
            ))}
          </div>
        ) : null}

        <div className="mb-2 flex items-center gap-2">
          <DropdownMenu open={refPickerOpen} onOpenChange={setRefPickerOpen}>
            <DropdownMenuTrigger asChild>
              <Button type="button" variant="outline" size="sm" className="h-8 text-xs">
                <AtSignIcon className="size-3" />
                Reference chat
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="max-h-60 w-56 overflow-y-auto">
              {threads.filter((t) => t.id !== activeThreadId).length === 0 ? (
                <DropdownMenuItem disabled>No other threads</DropdownMenuItem>
              ) : (
                threads
                  .filter((t) => t.id !== activeThreadId)
                  .map((thread) => (
                    <DropdownMenuItem
                      key={thread.id}
                      onSelect={(e) => {
                        e.preventDefault()
                        attachReferencedThread(thread)
                      }}
                    >
                      {threadLabel(thread)}
                    </DropdownMenuItem>
                  ))
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>

        <div className="flex items-end gap-2">
          <Textarea
            data-testid="chat-input"
            placeholder="Ask about your org, CRM, reports, or request changes…"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onComposerKeyDown}
            rows={2}
            className="min-h-0 resize-none text-sm"
            disabled={streaming}
          />
          {streaming && activeTurnId ? (
            <Button
              type="button"
              size="icon"
              variant="destructive"
              data-testid="chat-stop-btn"
              aria-label="Stop response"
              disabled={cancelling}
              onClick={() => void handleStopTurn()}
            >
              {cancelling ? <Loader2Icon className="animate-spin" /> : <SquareIcon />}
            </Button>
          ) : (
            <Button
              type="button"
              size="icon"
              data-testid="chat-send-btn"
              aria-label="Send message"
              disabled={streaming || !input.trim()}
              onClick={() => void sendMessage()}
            >
              {streaming ? <Loader2Icon className="animate-spin" /> : <SendIcon />}
            </Button>
          )}
        </div>
      </footer>
    </aside>
  )
}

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
