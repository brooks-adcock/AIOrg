import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'

import { cancelChatTurn, subscribeChatTurnEvents } from './chat-api'
import type {
  ChatMessage,
  ChatRealtimeSubscription,
  ChatStreamEvent,
  ChatThreadDetail,
  ChatTurnRecord,
  ChatUiEffects,
  LiveToolCall,
  ThreadSummary,
  UiCard,
  UsageSnapshot,
} from './chat-types'

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError'
}

export function useChatTurnStream({
  activeThreadId,
  onUiEffects,
  setMessages,
  setThreads,
  setUsage,
  setChatError,
  setReferencedThreads,
  invalidateThreads,
  onTurnFinished,
}: {
  activeThreadId: string | null
  onUiEffects: (effects: ChatUiEffects) => void
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>
  setThreads: Dispatch<SetStateAction<ThreadSummary[]>>
  setUsage: Dispatch<SetStateAction<UsageSnapshot | null>>
  setChatError: Dispatch<SetStateAction<string | null>>
  setReferencedThreads: Dispatch<SetStateAction<import('./chat-types').ReferencedThread[]>>
  invalidateThreads: () => void
  onTurnFinished: () => void | Promise<void>
}) {
  const [streaming, setStreaming] = useState(false)
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null)
  const [cancelling, setCancelling] = useState(false)
  const [streamingText, setStreamingText] = useState('')
  const [thinkingSteps, setThinkingSteps] = useState<Array<{ text: string }>>([])
  const [streamingTools, setStreamingTools] = useState<LiveToolCall[]>([])
  const [streamingCards, setStreamingCards] = useState<UiCard[]>([])
  const [streamUsage, setStreamUsage] = useState<UsageSnapshot | null>(null)
  const streamAbortRef = useRef<AbortController | null>(null)

  const clearStreamingState = useCallback(() => {
    setStreaming(false)
    setActiveTurnId(null)
    setCancelling(false)
    setStreamingText('')
    setThinkingSteps([])
    setStreamingTools([])
    setStreamingCards([])
  }, [])

  const abortActiveStream = useCallback(() => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    clearStreamingState()
  }, [clearStreamingState])

  const resetStreamBuffers = useCallback(() => {
    setStreamingText('')
    setThinkingSteps([])
    setStreamingTools([])
    setStreamingCards([])
    setStreamUsage(null)
  }, [])

  useEffect(() => {
    return () => {
      streamAbortRef.current?.abort()
      streamAbortRef.current = null
    }
  }, [])

  const handleStreamEvent = useCallback(
    (controller: AbortController, evt: ChatStreamEvent) => {
      if (controller.signal.aborted) return
      switch (evt.type) {
        case 'thinking_delta':
          setThinkingSteps((prev) => {
            const last = prev[prev.length - 1]
            if (last) {
              return [...prev.slice(0, -1), { text: last.text + evt.text }]
            }
            return [{ text: evt.text }]
          })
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
          onUiEffects(evt.effects)
          break
        case 'usage_snapshot':
          setStreamUsage(evt.usage)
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
            invalidateThreads()
          }
          setReferencedThreads([])
          void onTurnFinished()
          break
        }
      }
    },
    [
      clearStreamingState,
      invalidateThreads,
      onTurnFinished,
      onUiEffects,
      setChatError,
      setMessages,
      setReferencedThreads,
      setThreads,
      setUsage,
    ],
  )

  const attachTurnSubscription = useCallback(
    async (
      threadId: string,
      turnId: string,
      realtime: ChatRealtimeSubscription,
      afterSeq: number,
      controller: AbortController,
    ) => {
      try {
        await subscribeChatTurnEvents({
          threadId,
          turnId,
          realtime,
          afterSeq,
          signal: controller.signal,
          onEvent: (evt) => handleStreamEvent(controller, evt),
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
    [clearStreamingState, handleStreamEvent, setChatError],
  )

  const resumeActiveTurn = useCallback(
    (threadId: string, activeTurn: ChatTurnRecord, realtime: ChatRealtimeSubscription) => {
      resetStreamBuffers()
      setStreaming(true)
      setActiveTurnId(activeTurn.id)
      const controller = new AbortController()
      streamAbortRef.current = controller
      void attachTurnSubscription(threadId, activeTurn.id, realtime, 0, controller)
    },
    [attachTurnSubscription, resetStreamBuffers],
  )

  const beginStreamForTurn = useCallback(
    (
      threadId: string,
      turnId: string,
      realtime: ChatRealtimeSubscription,
      controller: AbortController,
    ) => {
      setActiveTurnId(turnId)
      void attachTurnSubscription(threadId, turnId, realtime, 0, controller)
    },
    [attachTurnSubscription],
  )

  const prepareOutgoingTurn = useCallback(
    (controller: AbortController) => {
      streamAbortRef.current = controller
      setStreaming(true)
      setActiveTurnId(null)
      resetStreamBuffers()
    },
    [resetStreamBuffers],
  )

  const handleStopTurn = useCallback(async () => {
    if (!activeThreadId || !activeTurnId || cancelling) return
    setCancelling(true)
    try {
      const updatedTurn = await cancelChatTurn(activeThreadId, activeTurnId)
      if (
        updatedTurn.status === 'cancelled' ||
        updatedTurn.status === 'succeeded' ||
        updatedTurn.status === 'failed'
      ) {
        abortActiveStream()
        await onTurnFinished()
      }
    } catch (err) {
      setCancelling(false)
      setChatError(errorMessage(err, 'Failed to stop chat response.'))
    }
  }, [abortActiveStream, activeThreadId, activeTurnId, cancelling, onTurnFinished, setChatError])

  return {
    streaming,
    activeTurnId,
    cancelling,
    streamingText,
    thinkingSteps,
    streamingTools,
    streamingCards,
    streamUsage,
    streamAbortRef,
    clearStreamingState,
    abortActiveStream,
    prepareOutgoingTurn,
    beginStreamForTurn,
    resumeActiveTurn,
    handleStopTurn,
    applyThreadActiveTurn: (threadId: string, data: ChatThreadDetail) => {
      const activeTurn = data.active_turn
      if (
        activeTurn &&
        (activeTurn.status === 'queued' || activeTurn.status === 'running')
      ) {
        resumeActiveTurn(
          threadId,
          activeTurn,
          data.realtime ?? { mode: 'poll', channel: '' },
        )
      }
    },
  }
}