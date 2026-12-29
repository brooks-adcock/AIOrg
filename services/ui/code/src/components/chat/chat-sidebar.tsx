import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'

import {
  createChatThread,
  deleteChatThread,
  fetchChatModels,
  getChatThread,
  listChatThreads,
  startChatTurn,
} from './chat-api'
import { ChatComposer } from './chat-composer'
import { ChatHeader } from './chat-header'
import { ChatMessageList } from './chat-message-list'
import {
  DEFAULT_CHAT_MODEL,
  threadLabel,
  type ChatMessage,
  type ChatSidebarProps,
  type ChatUiContext,
  type ChatUiEffects,
  type ReferencedThread,
  type ThreadSummary,
  type UiCard,
  type UsageSnapshot,
} from './chat-types'
import { useChatTurnStream } from './use-chat-turn-stream'

export type { ChatSidebarProps, ChatUiContext, ChatUiEffects }

function applyNavigateEffects(
  effects: ChatUiEffects,
  handlers: Pick<ChatSidebarProps, 'onNavigateView' | 'onOpenNode'>,
) {
  const nav = effects.navigate
  if (!nav) return
  if (nav.view && handlers.onNavigateView) handlers.onNavigateView(nav.view)
  if (nav.node_id && nav.node_type && handlers.onOpenNode) {
    handlers.onOpenNode({ id: nav.node_id, nodeType: nav.node_type, title: nav.title })
  }
}

function errorMessage(err: unknown, fallback: string) {
  return err instanceof Error && err.message ? err.message : fallback
}
const isAbortError = (err: unknown) => err instanceof DOMException && err.name === 'AbortError'

function usageFrom(t: {
  saturation_pct?: number
  recommend_new_chat?: boolean
  context_tokens?: number
}): UsageSnapshot {
  return {
    saturation_pct: t.saturation_pct,
    recommend_new_chat: t.recommend_new_chat,
    context_tokens: t.context_tokens,
  }
}

export function ChatSidebar({
  open,
  onClose,
  uiContext,
  onUiEffects,
  onOpenNode,
  onNavigateView,
}: ChatSidebarProps) {
  const queryClient = useQueryClient()
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [model, setModel] = useState(DEFAULT_CHAT_MODEL)
  const [input, setInput] = useState('')
  const [referencedThreads, setReferencedThreads] = useState<ReferencedThread[]>([])
  const [refPickerOpen, setRefPickerOpen] = useState(false)
  const [usage, setUsage] = useState<UsageSnapshot | null>(null)
  const [chatError, setChatError] = useState<string | null>(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const scrollAnchorRef = useRef<HTMLDivElement>(null)

  const threadsQuery = useQuery({
    queryKey: ['chat', 'threads'],
    queryFn: ({ signal }) => listChatThreads(signal),
    enabled: open,
  })
  const modelsQuery = useQuery({
    queryKey: ['chat', 'models'],
    queryFn: ({ signal }) => fetchChatModels(signal),
    enabled: open,
  })
  const threads = threadsQuery.data ?? []
  const availableModels = useMemo(() => {
    const ids = (modelsQuery.data ?? []).map((m) => m.id).filter(Boolean)
    return ids.length > 0 ? ids : [DEFAULT_CHAT_MODEL]
  }, [modelsQuery.data])

  useEffect(() => {
    if (availableModels.length === 0) return
    setModel((current) => (availableModels.includes(current) ? current : availableModels[0]!))
  }, [availableModels])
  useEffect(() => {
    if (threadsQuery.error && !isAbortError(threadsQuery.error)) {
      setChatError(errorMessage(threadsQuery.error, 'Failed to load chat threads.'))
    }
  }, [threadsQuery.error])

  const invalidateThreads = useCallback(
    () => void queryClient.invalidateQueries({ queryKey: ['chat', 'threads'] }),
    [queryClient],
  )
  const setThreads = useCallback(
    (updater: React.SetStateAction<ThreadSummary[]>) => {
      queryClient.setQueryData<ThreadSummary[]>(['chat', 'threads'], (prev) => {
        const base = prev ?? []
        return typeof updater === 'function' ? updater(base) : updater
      })
    },
    [queryClient],
  )
  const handleUiEffects = useCallback(
    (effects: ChatUiEffects) => {
      onUiEffects(effects)
      applyNavigateEffects(effects, { onNavigateView, onOpenNode })
    },
    [onNavigateView, onOpenNode, onUiEffects],
  )
  const reloadActiveThread = useCallback(async () => {
    if (!activeThreadId) return
    const data = await getChatThread(activeThreadId)
    setMessages(data.messages ?? [])
    setUsage(usageFrom(data))
  }, [activeThreadId])

  const {
    streaming,
    activeTurnId,
    cancelling,
    streamingText,
    thinkingSteps,
    streamingTools,
    streamingCards,
    abortActiveStream,
    clearStreamingState,
    prepareOutgoingTurn,
    beginStreamForTurn,
    applyThreadActiveTurn,
    handleStopTurn,
    streamAbortRef,
  } = useChatTurnStream({
    activeThreadId,
    onUiEffects: handleUiEffects,
    setMessages,
    setThreads,
    setUsage,
    setChatError,
    setReferencedThreads,
    invalidateThreads,
    onTurnFinished: reloadActiveThread,
  })

  const saturationPct = useMemo(() => {
    if (typeof usage?.saturation_pct === 'number') return usage.saturation_pct
    const active = threads.find((t) => t.id === activeThreadId)
    return typeof active?.saturation_pct === 'number' ? active.saturation_pct : 0
  }, [usage, threads, activeThreadId])
  const recommendNewChat = usage?.recommend_new_chat === true || saturationPct >= 80
  useEffect(() => {
    scrollAnchorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, streamingText, thinkingSteps, streamingCards, chatError])

  const loadThread = useCallback(
    async (threadId: string) => {
      abortActiveStream()
      setChatError(null)
      try {
        const data = await getChatThread(threadId)
        setActiveThreadId(threadId)
        setMessages(data.messages ?? [])
        if (data.model && availableModels.includes(data.model)) setModel(data.model)
        setUsage(usageFrom(data))
        setReferencedThreads([])
        applyThreadActiveTurn(threadId, data)
      } catch (err) {
        setChatError(errorMessage(err, 'Failed to load chat thread.'))
      }
    },
    [abortActiveStream, applyThreadActiveTurn, availableModels],
  )

  const createThread = useCallback(
    async (opts?: { parent_thread_id?: string; title?: string }) => {
      const thread = await createChatThread({
        model,
        title: opts?.title,
        parent_thread_id: opts?.parent_thread_id,
      })
      setThreads((prev) => [thread, ...prev.filter((t) => t.id !== thread.id)])
      void invalidateThreads()
      return thread
    },
    [invalidateThreads, model, setThreads],
  )

  const adoptNewThread = useCallback((thread: ThreadSummary, refs?: ReferencedThread[]) => {
    setActiveThreadId(thread.id)
    setUsage(usageFrom(thread))
    if (refs) setReferencedThreads(refs)
  }, [])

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
      if (thread.id) adoptNewThread(thread)
    } catch (err) {
      setChatError(errorMessage(err, 'Failed to create chat thread.'))
    }
  }, [abortActiveStream, adoptNewThread, createThread])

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
      if (thread.id) {
        adoptNewThread(thread, prev ? [{ id: prev.id, title: threadLabel(prev) }] : [])
      }
    } catch (err) {
      setChatError(errorMessage(err, 'Failed to create chat thread.'))
    }
  }, [abortActiveStream, activeThreadId, adoptNewThread, createThread, startNewChat, threads])

  const deleteThread = useCallback(
    async (threadId: string) => {
      try {
        await deleteChatThread(threadId)
        setThreads((prev) => prev.filter((t) => t.id !== threadId))
        invalidateThreads()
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
    [abortActiveStream, activeThreadId, invalidateThreads, setThreads],
  )

  const afterConfirmRefetch = useCallback(
    async (messageId: string, cardId: string, next: UiCard) => {
      setMessages((prev) =>
        prev.map((msg) =>
          msg.id === messageId
            ? { ...msg, ui_cards: (msg.ui_cards ?? []).map((c) => (c.id === cardId ? next : c)) }
            : msg,
        ),
      )
      if (activeThreadId) {
        await loadThread(activeThreadId)
        invalidateThreads()
      }
    },
    [activeThreadId, invalidateThreads, loadThread],
  )

  const sendMessage = useCallback(async () => {
    const text = input.trim()
    if (!text || streaming) return
    const optimisticUser: ChatMessage = {
      id: `local-user-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      role: 'user',
      content: text,
    }
    const controller = new AbortController()
    setChatError(null)
    setMessages((prev) => [...prev, optimisticUser])
    setInput('')
    prepareOutgoingTurn(controller)
    try {
      let threadId = activeThreadId
      if (!threadId) {
        const created = await createThread()
        if (!created.id) throw new Error('Failed to create chat thread.')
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
          referenced_thread_ids: referencedThreads.map((t) => t.id),
        },
        controller.signal,
      )
      if (controller.signal.aborted) return
      setMessages((prev) => prev.map((m) => (m.id === optimisticUser.id ? res.user_message : m)))
      beginStreamForTurn(threadId, res.turn.id, res.realtime, controller)
    } catch (err) {
      if (isAbortError(err) || controller.signal.aborted) return
      clearStreamingState()
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      setMessages((prev) => prev.filter((m) => m.id !== optimisticUser.id))
      setInput((current) => (current.trim() ? current : text))
      setChatError(errorMessage(err, 'Failed to send chat message.'))
    }
  }, [activeThreadId, beginStreamForTurn, clearStreamingState, createThread, input, model, prepareOutgoingTurn, referencedThreads, streamAbortRef, streaming, uiContext])

  const attachReferencedThread = useCallback(
    (thread: ThreadSummary) => {
      if (thread.id === activeThreadId) return
      setReferencedThreads((prev) =>
        prev.some((t) => t.id === thread.id) ? prev : [...prev, { id: thread.id, title: threadLabel(thread) }],
      )
      setRefPickerOpen(false)
    },
    [activeThreadId],
  )

  if (!open) return null

  return (
    <aside
      data-testid="chat-sidebar"
      aria-label="AIOrg Assistant"
      className="flex h-full w-[var(--chat-sidebar-width)] shrink-0 flex-col border-l border-border bg-sidebar text-sidebar-foreground"
    >
      <ChatHeader
        threads={threads}
        activeThreadId={activeThreadId}
        model={model}
        availableModels={availableModels}
        saturationPct={saturationPct}
        recommendNewChat={recommendNewChat}
        historyOpen={historyOpen}
        onHistoryOpenChange={setHistoryOpen}
        onStartNewChat={() => void startNewChat()}
        onLoadThread={(id) => void loadThread(id)}
        onDeleteThread={(id) => void deleteThread(id)}
        onModelChange={setModel}
        onClose={onClose}
        onStartNewChatFromSaturation={() => void startNewChatFromSaturation()}
      />
      <ChatMessageList
        messages={messages}
        streaming={streaming}
        streamingText={streamingText}
        thinkingSteps={thinkingSteps}
        streamingTools={streamingTools}
        streamingCards={streamingCards}
        chatError={chatError}
        activeThreadId={activeThreadId}
        scrollAnchorRef={scrollAnchorRef}
        onPromptSelect={setInput}
        onUiEffects={handleUiEffects}
        onOpenNode={onOpenNode}
        onCardUpdated={(messageId, cardId, next) => void afterConfirmRefetch(messageId, cardId, next)}
      />
      <ChatComposer
        input={input}
        onInputChange={setInput}
        onSend={() => void sendMessage()}
        onStop={() => void handleStopTurn()}
        streaming={streaming}
        activeTurnId={activeTurnId}
        cancelling={cancelling}
        referencedThreads={referencedThreads}
        refPickerOpen={refPickerOpen}
        onRefPickerOpenChange={setRefPickerOpen}
        threads={threads}
        activeThreadId={activeThreadId}
        onAttachReferencedThread={attachReferencedThread}
        onRemoveReferencedThread={(id) => setReferencedThreads((prev) => prev.filter((t) => t.id !== id))}
      />
    </aside>
  )
}