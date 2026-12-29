import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const {
  mockConfigure,
  mockConnect,
  mockUnsubscribe,
  mockClose,
} = vi.hoisted(() => ({
  mockConfigure: vi.fn(),
  mockConnect: vi.fn(),
  mockUnsubscribe: vi.fn(),
  mockClose: vi.fn(),
}))

let subscribeHandlers: {
  next?: (data: unknown) => void
  error?: (err: unknown) => void
} = {}

vi.mock('aws-amplify', () => ({
  Amplify: { configure: mockConfigure },
}))

vi.mock('aws-amplify/data', () => ({
  events: { connect: mockConnect },
}))

import {
  cancelChatTurn,
  startChatTurn,
  subscribeChatTurnEvents,
} from './chat-api'
import type { ChatStreamEvent } from './chat-types'

const API = 'http://localhost:8888'
const threadId = 't1'
const turnId = 'th1'

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('subscribeChatTurnEvents', () => {
  const fetchMock = vi.fn()
  const fetchUrls: string[] = []

  const realtimeAppSync = {
    mode: 'appsync_events' as const,
    http_domain: 'abc.appsync-api.us-east-1.amazonaws.com',
    realtime_domain: 'abc.appsync-realtime-api.us-east-1.amazonaws.com',
    region: 'us-east-1',
    channel: '/chat/t1/th1',
    authorization_token: 'jwt-tok',
  }

  beforeEach(() => {
    subscribeHandlers = {}
    mockConfigure.mockReset()
    mockConnect.mockReset()
    mockUnsubscribe.mockReset()
    mockClose.mockReset()
    fetchMock.mockReset()
    fetchUrls.length = 0

    mockConnect.mockImplementation(async () => ({
      subscribe: (handlers: typeof subscribeHandlers) => {
        subscribeHandlers = handlers
        return { unsubscribe: mockUnsubscribe, ready: Promise.resolve() }
      },
      close: mockClose,
    }))

    fetchMock.mockImplementation((input: RequestInfo | URL) => {
      const urlStr =
        typeof input === 'string'
          ? input
          : input instanceof Request
            ? input.url
            : input.toString()
      fetchUrls.push(urlStr)
      return Promise.resolve(new Response('not mocked', { status: 404 }))
    })

    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('wires AppSync Lambda auth, awaits ready, dedupes seq, ignores foreign turn_id, closes on done', async () => {
    let readyResolve: () => void = () => {}
    const ready = new Promise<void>((r) => {
      readyResolve = r
    })

    mockConnect.mockImplementation(async () => ({
      subscribe: (handlers: typeof subscribeHandlers) => {
        subscribeHandlers = handlers
        return { unsubscribe: mockUnsubscribe, ready }
      },
      close: mockClose,
    }))

    fetchMock.mockImplementation((input: RequestInfo | URL) => {
      const urlStr =
        typeof input === 'string'
          ? input
          : input instanceof Request
            ? input.url
            : input.toString()
      fetchUrls.push(urlStr)

      if (urlStr.includes('/events?after_seq=0')) {
        return Promise.resolve(
          jsonResponse({
            turn: { id: turnId, thread_id: threadId, status: 'running', last_seq: 1 },
            events: [
              { type: 'text_delta', text: 'catch', seq: 1, turn_id: turnId },
            ],
          }),
        )
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })

    const received: ChatStreamEvent[] = []
    const subPromise = subscribeChatTurnEvents({
      threadId,
      turnId,
      realtime: realtimeAppSync,
      afterSeq: 0,
      onEvent: (evt) => received.push(evt),
    })

    await vi.waitFor(() => expect(mockConnect).toHaveBeenCalled())
    expect(fetchUrls.some((u) => u.includes('/events?after_seq=0'))).toBe(false)

    readyResolve()
    await vi.waitFor(() =>
      expect(fetchUrls.some((u) => u.includes('/events?after_seq=0'))).toBe(true),
    )

    expect(mockConfigure).toHaveBeenCalledWith({
      API: {
        Events: {
          endpoint: 'https://abc.appsync-api.us-east-1.amazonaws.com/event',
          region: 'us-east-1',
          defaultAuthMode: 'lambda',
        },
      },
    })
    expect(mockConnect).toHaveBeenCalledWith('/chat/t1/th1', {
      authMode: 'lambda',
      authToken: 'jwt-tok',
    })

    subscribeHandlers.next?.({
      event: { type: 'text_delta', text: 'dup', seq: 1, turn_id: turnId },
    })
    subscribeHandlers.next?.({
      event: { type: 'text_delta', text: 'foreign', seq: 99, turn_id: 'other-turn' },
    })
    subscribeHandlers.next?.({
      event: { type: 'text_delta', text: 'live', seq: 2, turn_id: turnId },
    })
    subscribeHandlers.next?.({
      event: { type: 'done', status: 'succeeded', seq: 3, turn_id: turnId },
    })

    await subPromise

    expect(received.map((e) => e.seq)).toEqual([1, 2, 3])
    expect(
      received.some((e) => e.type === 'text_delta' && e.text === 'foreign'),
    ).toBe(false)
    expect(mockUnsubscribe).toHaveBeenCalled()
    expect(mockClose).toHaveBeenCalled()
  })

  it('falls back to /events polling on WebSocket connect failure', async () => {
    mockConnect.mockRejectedValue(new Error('websocket unavailable'))

    let eventsCall = 0
    fetchMock.mockImplementation((input: RequestInfo | URL) => {
      const urlStr =
        typeof input === 'string'
          ? input
          : input instanceof Request
            ? input.url
            : input.toString()
      fetchUrls.push(urlStr)

      if (!urlStr.includes('/events?')) {
        return Promise.resolve(new Response('not found', { status: 404 }))
      }

      eventsCall += 1
      if (urlStr.includes('after_seq=0')) {
        return Promise.resolve(
          jsonResponse({
            turn: { id: turnId, thread_id: threadId, status: 'running', last_seq: 1 },
            events: [{ type: 'text_delta', text: 'poll-1', seq: 1, turn_id: turnId }],
          }),
        )
      }
      if (urlStr.includes('after_seq=1')) {
        return Promise.resolve(
          jsonResponse({
            turn: { id: turnId, thread_id: threadId, status: 'succeeded', last_seq: 2 },
            events: [{ type: 'done', status: 'succeeded', seq: 2, turn_id: turnId }],
          }),
        )
      }
      return Promise.resolve(
        jsonResponse({
          turn: { id: turnId, thread_id: threadId, status: 'succeeded', last_seq: 2 },
          events: [],
        }),
      )
    })

    const received: ChatStreamEvent[] = []
    await subscribeChatTurnEvents({
      threadId,
      turnId,
      realtime: realtimeAppSync,
      onEvent: (evt) => received.push(evt),
      pollIntervalMs: 10,
    })

    expect(received.map((e) => e.seq)).toEqual([1, 2])
    expect(eventsCall).toBeGreaterThanOrEqual(2)
    expect(mockConnect).toHaveBeenCalled()
  })

  it('falls back to /events polling when subscription.error fires', async () => {
    let catchUpDone = false
    fetchMock.mockImplementation((input: RequestInfo | URL) => {
      const urlStr =
        typeof input === 'string'
          ? input
          : input instanceof Request
            ? input.url
            : input.toString()
      fetchUrls.push(urlStr)

      if (!urlStr.includes('/events?')) {
        return Promise.resolve(new Response('not found', { status: 404 }))
      }
      if (urlStr.includes('after_seq=0') && !catchUpDone) {
        catchUpDone = true
        return Promise.resolve(
          jsonResponse({
            turn: { id: turnId, thread_id: threadId, status: 'running', last_seq: 0 },
            events: [],
          }),
        )
      }
      if (urlStr.includes('after_seq=0')) {
        return Promise.resolve(
          jsonResponse({
            turn: { id: turnId, thread_id: threadId, status: 'running', last_seq: 1 },
            events: [{ type: 'text_delta', text: 'from-poll', seq: 1, turn_id: turnId }],
          }),
        )
      }
      return Promise.resolve(
        jsonResponse({
          turn: { id: turnId, thread_id: threadId, status: 'succeeded', last_seq: 2 },
          events: [{ type: 'done', status: 'succeeded', seq: 2, turn_id: turnId }],
        }),
      )
    })

    const received: ChatStreamEvent[] = []
    const subPromise = subscribeChatTurnEvents({
      threadId,
      turnId,
      realtime: realtimeAppSync,
      onEvent: (evt) => received.push(evt),
      pollIntervalMs: 10,
    })

    await vi.waitFor(() => expect(mockConnect).toHaveBeenCalled())
    subscribeHandlers.error?.(new Error('socket dropped'))
    await subPromise

    expect(received.map((e) => e.seq)).toEqual([1, 2])
  })

  it('poll mode delivers events in seq order without events.connect', async () => {
    let eventsCall = 0
    fetchMock.mockImplementation((input: RequestInfo | URL) => {
      const urlStr =
        typeof input === 'string'
          ? input
          : input instanceof Request
            ? input.url
            : input.toString()
      fetchUrls.push(urlStr)

      if (!urlStr.includes('/events?')) {
        return Promise.resolve(new Response('not found', { status: 404 }))
      }
      eventsCall += 1
      if (urlStr.includes('after_seq=0')) {
        return Promise.resolve(
          jsonResponse({
            turn: { id: turnId, thread_id: threadId, status: 'running', last_seq: 1 },
            events: [{ type: 'text_delta', text: 'a', seq: 1, turn_id: turnId }],
          }),
        )
      }
      if (urlStr.includes('after_seq=1')) {
        return Promise.resolve(
          jsonResponse({
            turn: { id: turnId, thread_id: threadId, status: 'succeeded', last_seq: 2 },
            events: [{ type: 'done', status: 'succeeded', seq: 2, turn_id: turnId }],
          }),
        )
      }
      return Promise.resolve(
        jsonResponse({
          turn: { id: turnId, thread_id: threadId, status: 'succeeded', last_seq: 2 },
          events: [],
        }),
      )
    })

    const received: ChatStreamEvent[] = []
    await subscribeChatTurnEvents({
      threadId,
      turnId,
      realtime: { mode: 'poll', channel: '/local' },
      onEvent: (evt) => received.push(evt),
      pollIntervalMs: 10,
    })

    expect(received.map((e) => e.seq)).toEqual([1, 2])
    expect(eventsCall).toBeGreaterThanOrEqual(2)
    expect(mockConnect).not.toHaveBeenCalled()
  })

  it('poll mode emits synthetic error after 5 fetch failures or on 404', async () => {
    fetchMock.mockImplementation(() => {
      return Promise.resolve(new Response('missing', { status: 404 }))
    })

    const received: ChatStreamEvent[] = []
    await subscribeChatTurnEvents({
      threadId,
      turnId,
      realtime: { mode: 'poll', channel: '/local' },
      onEvent: (evt) => received.push(evt),
      pollIntervalMs: 1,
    })

    expect(received).toHaveLength(1)
    expect(received[0]?.type).toBe('error')
    expect(mockConnect).not.toHaveBeenCalled()

    fetchMock.mockReset()
    let failCount = 0
    fetchMock.mockImplementation(() => {
      failCount += 1
      return Promise.reject(new Error('network down'))
    })

    const received2: ChatStreamEvent[] = []
    await subscribeChatTurnEvents({
      threadId,
      turnId,
      realtime: { mode: 'poll', channel: '/local' },
      onEvent: (evt) => received2.push(evt),
      pollIntervalMs: 1,
    })

    expect(failCount).toBe(5)
    expect(received2).toHaveLength(1)
    expect(received2[0]?.type).toBe('error')
  })
})

describe('startChatTurn and cancelChatTurn', () => {
  const fetchMock = vi.fn()

  beforeEach(() => {
    fetchMock.mockReset()
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('POST /turns and POST /cancel with expected shapes', async () => {
    const startBody = {
      message: 'hello',
      model: 'claude-sonnet-4-6',
      ui_context: { active_view: 'operational_map' },
      referenced_thread_ids: ['ref-1'],
    }

    const turnRecord = {
      id: turnId,
      thread_id: threadId,
      status: 'queued' as const,
    }

    fetchMock
      .mockResolvedValueOnce(
        jsonResponse({
          turn: turnRecord,
          user_message: { id: 'um1', role: 'user', content: 'hello' },
          realtime: { mode: 'poll', channel: '/local' },
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          turn: { ...turnRecord, status: 'cancelled' },
        }),
      )

    const started = await startChatTurn(threadId, startBody)
    const cancelled = await cancelChatTurn(threadId, turnId)

    expect(fetchMock).toHaveBeenCalledTimes(2)

    const [startUrl, startInit] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(startUrl).toBe(`${API}/v1/chat/threads/${threadId}/turns`)
    expect(startInit.method).toBe('POST')
    expect(startInit.headers).toEqual({ 'Content-Type': 'application/json' })
    expect(JSON.parse(String(startInit.body))).toEqual(startBody)
    expect(started.turn).toEqual(turnRecord)
    expect(started.user_message.content).toBe('hello')
    expect(started.realtime.mode).toBe('poll')
    expect(started.realtime.channel).toBe('/local')

    const [cancelUrl, cancelInit] = fetchMock.mock.calls[1] as [string, RequestInit]
    expect(cancelUrl).toBe(
      `${API}/v1/chat/threads/${threadId}/turns/${turnId}/cancel`,
    )
    expect(cancelInit.method).toBe('POST')
    expect(cancelled.status).toBe('cancelled')
  })
})