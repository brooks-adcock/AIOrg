import { apiBase, parseApiError } from '@/lib/api'

import type {
  ChatModelOption,
  ChatStreamEvent,
  ChatThreadDetail,
  ChatTurnRecord,
  ChatTurnStatus,
  ChatUiContext,
  ChatUiEffects,
  ChatRealtimeSubscription,
  StartChatTurnResponse,
  SmeDraftReviewCard,
  ThreadSummary,
} from './chat-types'

export async function fetchChatModels(signal?: AbortSignal): Promise<ChatModelOption[]> {
  const res = await fetch(`${apiBase}/v1/models`, { signal })
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { models?: ChatModelOption[] }
  return data.models ?? []
}

export async function listChatThreads(signal?: AbortSignal): Promise<ThreadSummary[]> {
  const res = await fetch(`${apiBase}/v1/chat/threads`, { signal })
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { threads?: ThreadSummary[] }
  return data.threads ?? []
}

export async function getChatThread(
  threadId: string,
  signal?: AbortSignal,
): Promise<ChatThreadDetail> {
  const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}`, { signal })
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as ChatThreadDetail
}

export async function createChatThread(body: {
  model: string
  title?: string
  parent_thread_id?: string
}): Promise<ThreadSummary> {
  const res = await fetch(`${apiBase}/v1/chat/threads`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as ThreadSummary
}

export async function deleteChatThread(threadId: string): Promise<void> {
  const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}`, {
    method: 'DELETE',
  })
  if (!res.ok) throw new Error(await parseApiError(res))
}

export async function confirmChatDraft(
  threadId: string,
  body: { message_id: string; card_id: string; decision: 'force' | 'cancel' },
): Promise<{ card?: SmeDraftReviewCard; ui_effects?: ChatUiEffects }> {
  const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}/confirm-draft`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as { card?: SmeDraftReviewCard; ui_effects?: ChatUiEffects }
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
): Promise<StartChatTurnResponse> {
  const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}/turns`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  })
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as StartChatTurnResponse
}

export async function fetchChatTurnEvents(
  threadId: string,
  turnId: string,
  afterSeq = 0,
  signal?: AbortSignal,
): Promise<{ turn: ChatTurnRecord; events: ChatStreamEvent[] }> {
  const res = await fetch(
    `${apiBase}/v1/chat/threads/${threadId}/turns/${turnId}/events?after_seq=${afterSeq}`,
    { signal },
  )
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as { turn: ChatTurnRecord; events: ChatStreamEvent[] }
}

export async function cancelChatTurn(threadId: string, turnId: string): Promise<ChatTurnRecord> {
  const res = await fetch(
    `${apiBase}/v1/chat/threads/${threadId}/turns/${turnId}/cancel`,
    { method: 'POST' },
  )
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { turn: ChatTurnRecord }
  return data.turn
}

function parseSseBlock(block: string): ChatStreamEvent[] {
  const events: ChatStreamEvent[] = []
  for (const line of block.split('\n')) {
    if (!line.startsWith('data: ')) continue
    try {
      const parsed = JSON.parse(line.slice(6)) as ChatStreamEvent
      if (parsed && typeof parsed.type === 'string') {
        events.push(parsed)
      }
    } catch {
      // Ignore malformed SSE JSON frames.
    }
  }
  return events
}

function isTerminalTurnStatus(status: ChatTurnStatus): boolean {
  return status === 'succeeded' || status === 'failed' || status === 'cancelled'
}

function sleepMs(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'))
      return
    }
    const timer = setTimeout(() => resolve(), ms)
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
  const record = data as Record<string, unknown>
  const inner = record.event ?? record
  if (!inner || typeof inner !== 'object') return null
  const evt = inner as ChatStreamEvent
  if (typeof evt.type === 'string') return evt
  return null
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

  const emitSyntheticTerminal = (turn: ChatTurnRecord) => {
    if (finished || opts.signal?.aborted) return
    const turn_id = opts.turnId
    if (turn.status === 'failed') {
      deliver({
        type: 'error',
        detail: turn.error_detail ?? undefined,
        turn_id,
      })
    } else if (turn.status === 'cancelled') {
      deliver({
        type: 'done',
        cancelled: true,
        status: 'cancelled',
        turn_id,
      })
    } else if (turn.status === 'succeeded') {
      deliver({
        type: 'done',
        status: 'succeeded',
        turn_id,
      })
    }
  }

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
    }
  }

  const applyTurnCatchUp = (turn: ChatTurnRecord, events: ChatStreamEvent[]) => {
    for (const evt of events) {
      deliver(evt)
    }
    if (!finished && isTerminalTurnStatus(turn.status)) {
      emitSyntheticTerminal(turn)
    }
  }

  const pollUntilDone = async () => {
    const interval = opts.pollIntervalMs ?? 600
    while (!finished && !opts.signal?.aborted) {
      try {
        const { turn, events } = await fetchChatTurnEvents(
          opts.threadId,
          opts.turnId,
          lastSeq,
          opts.signal,
        )
        for (const evt of events) {
          deliver(evt)
        }
        if (finished) break
        if (isTerminalTurnStatus(turn.status)) {
          emitSyntheticTerminal(turn)
          break
        }
      } catch (err) {
        if (opts.signal?.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        throw err
      }
      try {
        await sleepMs(interval, opts.signal)
      } catch {
        return
      }
    }
  }

  const waitForFinished = () =>
    new Promise<void>((resolve) => {
      if (finished || opts.signal?.aborted) {
        resolve()
        return
      }
      const onAbort = () => resolve()
      opts.signal?.addEventListener('abort', onAbort, { once: true })
      const tick = setInterval(() => {
        if (finished || opts.signal?.aborted) {
          clearInterval(tick)
          opts.signal?.removeEventListener('abort', onAbort)
          resolve()
        }
      }, 50)
    })

  const streamTurnSse = async () => {
    let res: Response
    try {
      res = await fetch(
        `${apiBase}/v1/chat/threads/${opts.threadId}/turns/${opts.turnId}/stream?after_seq=${lastSeq}`,
        { signal: opts.signal },
      )
    } catch {
      await pollUntilDone()
      return
    }
    if (!res.ok || !res.body) {
      await pollUntilDone()
      return
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    try {
      while (!finished && !opts.signal?.aborted) {
        const { value, done } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')

        let boundary = buffer.indexOf('\n\n')
        while (boundary !== -1) {
          const block = buffer.slice(0, boundary)
          buffer = buffer.slice(boundary + 2)
          for (const evt of parseSseBlock(block)) {
            deliver(evt)
          }
          boundary = buffer.indexOf('\n\n')
        }
      }

      buffer += decoder.decode().replace(/\r\n/g, '\n')
      if (buffer.trim() && !finished) {
        for (const evt of parseSseBlock(buffer)) {
          deliver(evt)
        }
      }
    } catch {
      // Fall through to poll fallback.
    }

    if (!finished && !opts.signal?.aborted) {
      await pollUntilDone()
    }
  }

  const subscribeAppSync = async () => {
    const { realtime } = opts
    if (
      realtime.mode !== 'appsync_events' ||
      !realtime.http_domain ||
      !realtime.authorization_token
    ) {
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
      subscribe: (handlers: {
        next: (data: unknown) => void
        error?: (err: unknown) => void
      }) => { unsubscribe: () => void }
      close: () => void | Promise<void>
    }

    let channel: EventsChannel | null = null
    let subscription: { unsubscribe: () => void } | null = null
    let pollFallbackStarted = false

    const startPollFallback = () => {
      if (pollFallbackStarted) return
      pollFallbackStarted = true
      void pollUntilDone().catch(() => {
        finished = true
      })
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
        error: () => {
          startPollFallback()
        },
      })

      try {
        const catchUp = await fetchChatTurnEvents(
          opts.threadId,
          opts.turnId,
          lastSeq,
          opts.signal,
        )
        applyTurnCatchUp(catchUp.turn, catchUp.events)
      } catch (err) {
        if (opts.signal?.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        startPollFallback()
      }

      if (!finished && !opts.signal?.aborted) {
        await waitForFinished()
        if (!finished && !opts.signal?.aborted && !pollFallbackStarted) {
          await pollUntilDone()
        } else if (pollFallbackStarted) {
          await waitForFinished()
        }
      }
    } catch {
      await pollUntilDone()
    } finally {
      subscription?.unsubscribe()
      try {
        await channel?.close()
      } catch {
        // Ignore close errors.
      }
    }
  }

  if (opts.realtime.mode === 'sse') {
    try {
      const catchUp = await fetchChatTurnEvents(
        opts.threadId,
        opts.turnId,
        lastSeq,
        opts.signal,
      )
      applyTurnCatchUp(catchUp.turn, catchUp.events)
    } catch (err) {
      if (opts.signal?.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
        return
      }
      // Continue to SSE stream / poll.
    }
    if (!finished && !opts.signal?.aborted) {
      await streamTurnSse()
    }
    return
  }

  await subscribeAppSync()
}

export async function streamChatTurn(
  threadId: string,
  body: {
    message: string
    model: string
    ui_context: ChatUiContext
    referenced_thread_ids: string[]
  },
  onEvent: (evt: ChatStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...body, stream: true }),
    signal,
  })
  if (!res.ok) {
    throw new Error(await parseApiError(res))
  }
  if (!res.body) {
    throw new Error('Empty response stream from server.')
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')

    let boundary = buffer.indexOf('\n\n')
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary)
      buffer = buffer.slice(boundary + 2)
      for (const evt of parseSseBlock(block)) {
        onEvent(evt)
      }
      boundary = buffer.indexOf('\n\n')
    }
  }

  buffer += decoder.decode().replace(/\r\n/g, '\n')
  if (buffer.trim()) {
    for (const evt of parseSseBlock(buffer)) {
      onEvent(evt)
    }
  }
}