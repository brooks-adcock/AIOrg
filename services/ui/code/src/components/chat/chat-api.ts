import { apiBase, parseApiError } from '@/lib/api'
import type {
  ChatModelOption,
  ChatRealtimeSubscription,
  ChatStreamEvent,
  ChatThreadDetail,
  ChatTurnRecord,
  ChatTurnStatus,
  ChatUiContext,
  ChatUiEffects,
  SmeDraftReviewCard,
  StartChatTurnResponse,
  ThreadSummary,
} from './chat-types'

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(`${apiBase}${path}`, { signal })
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as T
}
async function postJson<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const res = await fetch(`${apiBase}${path}`, {
    method: 'POST',
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  })
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as T
}

export const fetchChatModels = (signal?: AbortSignal) =>
  getJson<{ models?: ChatModelOption[] }>('/v1/models', signal).then((d) => d.models ?? [])
export const listChatThreads = (signal?: AbortSignal) =>
  getJson<{ threads?: ThreadSummary[] }>('/v1/chat/threads', signal).then((d) => d.threads ?? [])
export const getChatThread = (threadId: string, signal?: AbortSignal) =>
  getJson<ChatThreadDetail>(`/v1/chat/threads/${threadId}`, signal)
export const createChatThread = (body: {
  model: string
  title?: string
  parent_thread_id?: string
}) => postJson<ThreadSummary>('/v1/chat/threads', body)
export const deleteChatThread = async (threadId: string) => {
  const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}`, { method: 'DELETE' })
  if (!res.ok) throw new Error(await parseApiError(res))
}
export async function confirmChatDraft(
  threadId: string,
  body: { message_id: string; card_id: string; decision: 'force' | 'cancel' },
) {
  return postJson<{ card?: SmeDraftReviewCard; ui_effects?: ChatUiEffects }>(
    `/v1/chat/threads/${threadId}/confirm-draft`,
    body,
  )
}
export async function startChatTurn(
  threadId: string,
  body: {
    message: string
    model: string
    ui_context: ChatUiContext
    referenced_thread_ids: string[]
  },
  signal?: AbortSignal,
) {
  return postJson<StartChatTurnResponse>(`/v1/chat/threads/${threadId}/turns`, body, signal)
}
export async function fetchChatTurnEvents(
  threadId: string,
  turnId: string,
  afterSeq = 0,
  signal?: AbortSignal,
) {
  const res = await fetch(
    `${apiBase}/v1/chat/threads/${threadId}/turns/${turnId}/events?after_seq=${afterSeq}`,
    { signal },
  )
  if (!res.ok) {
    const err = new Error(await parseApiError(res)) as Error & { status?: number }
    err.status = res.status
    throw err
  }
  return (await res.json()) as { turn: ChatTurnRecord; events: ChatStreamEvent[] }
}
export const cancelChatTurn = (threadId: string, turnId: string) =>
  postJson<{ turn: ChatTurnRecord }>(`/v1/chat/threads/${threadId}/turns/${turnId}/cancel`).then(
    (d) => d.turn,
  )

const terminal = (s: ChatTurnStatus) => s === 'succeeded' || s === 'failed' || s === 'cancelled'
const aborted = (e: unknown) => e instanceof DOMException && e.name === 'AbortError'
function sleepMs(ms: number, signal?: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'))
      return
    }
    const timer = setTimeout(resolve, ms)
    signal?.addEventListener(
      'abort',
      () => {
        clearTimeout(timer)
        reject(new DOMException('Aborted', 'AbortError'))
      },
      { once: true },
    )
  })
}
function unwrapRealtimePayload(data: unknown): ChatStreamEvent | null {
  if (!data || typeof data !== 'object') return null
  const inner = ((data as Record<string, unknown>).event ?? data) as ChatStreamEvent
  return typeof inner?.type === 'string' ? inner : null
}

export async function subscribeChatTurnEvents(opts: {
  threadId: string
  turnId: string
  realtime: ChatRealtimeSubscription
  afterSeq?: number
  onEvent: (evt: ChatStreamEvent) => void
  signal?: AbortSignal
  pollIntervalMs?: number
}): Promise<void> {
  const initialAfterSeq = opts.afterSeq ?? 0
  let lastSeq = initialAfterSeq
  const seenSeqs = new Set<number>()
  let finished = false
  let latchDone = false
  let resolveLatch: (() => void) | undefined
  const completionLatch = new Promise<void>((r) => {
    resolveLatch = r
  })
  const releaseLatch = () => {
    if (!latchDone) {
      latchDone = true
      resolveLatch?.()
    }
  }
  opts.signal?.addEventListener('abort', releaseLatch, { once: true })
  const deliver = (evt: ChatStreamEvent) => {
    if (opts.signal?.aborted || finished) return
    if (evt.turn_id && evt.turn_id !== opts.turnId) return
    if (typeof evt.seq === 'number') {
      if (evt.seq <= initialAfterSeq || seenSeqs.has(evt.seq)) return
      seenSeqs.add(evt.seq)
      if (evt.seq > lastSeq) lastSeq = evt.seq
    }
    opts.onEvent(evt)
    if (evt.type === 'done' || evt.type === 'error') {
      finished = true
      releaseLatch()
    }
  }
  const finishTurn = (turn: ChatTurnRecord) => {
    if (finished || opts.signal?.aborted) return
    const turn_id = opts.turnId
    if (turn.status === 'failed') deliver({ type: 'error', detail: turn.error_detail ?? undefined, turn_id })
    else if (turn.status === 'cancelled') deliver({ type: 'done', cancelled: true, status: 'cancelled', turn_id })
    else if (turn.status === 'succeeded') deliver({ type: 'done', status: 'succeeded', turn_id })
  }
  const pollUntilDone = async () => {
    const interval = opts.pollIntervalMs ?? 350
    let consecutiveErrors = 0
    while (!finished && !opts.signal?.aborted) {
      try {
        const { turn, events } = await fetchChatTurnEvents(opts.threadId, opts.turnId, lastSeq, opts.signal)
        consecutiveErrors = 0
        events.forEach(deliver)
        if (finished) break
        if (terminal(turn.status)) {
          finishTurn(turn)
          break
        }
      } catch (err) {
        if (opts.signal?.aborted || aborted(err)) return
        if (++consecutiveErrors >= 5 || (err as { status?: number }).status === 404) {
          deliver({
            type: 'error',
            detail: err instanceof Error ? err.message : 'Lost connection to chat turn.',
            turn_id: opts.turnId,
          })
          return
        }
      }
      try {
        await sleepMs(interval, opts.signal)
      } catch {
        return
      }
    }
    releaseLatch()
  }
  const { realtime } = opts
  if (realtime.mode !== 'appsync_events' || !realtime.http_domain || !realtime.authorization_token) {
    await pollUntilDone()
    return
  }
  const { Amplify } = await import('aws-amplify')
  const { events } = await import('aws-amplify/data')
  Amplify.configure({
    API: {
      Events: {
        endpoint: `https://${realtime.http_domain}/event`,
        region: realtime.region ?? 'us-east-1',
        defaultAuthMode: 'lambda',
      },
    },
  })
  type EventsChannel = {
    subscribe: (h: {
      next: (d: unknown) => void
      error?: (err: unknown) => void
    }) => { unsubscribe: () => void; ready?: Promise<unknown> }
    close: () => void | Promise<void>
  }
  let channel: EventsChannel | null = null
  let subscription: { unsubscribe: () => void; ready?: Promise<unknown> } | null = null
  let pollStarted = false
  const startPollFallback = () => {
    if (pollStarted) return
    pollStarted = true
    void pollUntilDone()
  }
  try {
    channel = (await events.connect(realtime.channel, {
      authMode: 'lambda',
      authToken: realtime.authorization_token,
    })) as EventsChannel
    subscription = channel.subscribe({
      next: (data) => {
        const evt = unwrapRealtimePayload(data)
        if (evt) deliver(evt)
      },
      error: startPollFallback,
    })
    if (subscription?.ready instanceof Promise) {
      await Promise.race([
        subscription.ready.catch(() => undefined),
        sleepMs(3000, opts.signal).catch(() => undefined),
      ])
    }
    try {
      const cu = await fetchChatTurnEvents(opts.threadId, opts.turnId, lastSeq, opts.signal)
      cu.events.forEach(deliver)
      if (!finished && terminal(cu.turn.status)) finishTurn(cu.turn)
    } catch (err) {
      if (opts.signal?.aborted || aborted(err)) return
      startPollFallback()
    }
    if (!finished && !opts.signal?.aborted) await completionLatch
  } catch {
    await pollUntilDone()
  } finally {
    subscription?.unsubscribe()
    void channel?.close?.()
  }
}