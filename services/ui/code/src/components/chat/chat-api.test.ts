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

function sseReadableStream(frames: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder()
  let index = 0
  return new ReadableStream({
    pull(controller) {
      if (index < frames.length) {
        controller.enqueue(encoder.encode(frames[index]!))
        index += 1
      } else {
        controller.close()
      }
    },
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
        return { unsubscribe: mockUnsubscribe }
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

  it('wires AppSync Lambda auth, dedupes seq across catch-up and live events, never uses /stream', async () => {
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
      if (urlStr.includes('/stream')) {
        return Promise.resolve(new Response('forbidden', { status: 500 }))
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
    expect(mockUnsubscribe).toHaveBeenCalled()
    expect(mockClose).toHaveBeenCalled()
    expect(fetchUrls.some((u) => u.includes('/stream'))).toBe(false)
  })

  it('falls back to /events polling on WebSocket connect failure without /stream', async () => {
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
    expect(fetchUrls.some((u) => u.includes('/stream'))).toBe(false)
  })

  it('streams local sse mode without AppSync connect', async () => {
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
            turn: { id: turnId, thread_id: threadId, status: 'running', last_seq: 0 },
            events: [],
          }),
        )
      }
      if (urlStr.includes('/stream?after_seq=0')) {
        const body = sseReadableStream([
          `data: ${JSON.stringify({ type: 'text_delta', text: 'hi', seq: 1, turn_id: turnId })}\n\n`,
          `data: ${JSON.stringify({ type: 'done', status: 'succeeded', seq: 2, turn_id: turnId })}\n\n`,
        ])
        return Promise.resolve(new Response(body, { status: 200 }))
      }
      return Promise.resolve(new Response('not found', { status: 404 }))
    })

    const received: ChatStreamEvent[] = []
    await subscribeChatTurnEvents({
      threadId,
      turnId,
      realtime: { mode: 'sse', channel: '/local' },
      onEvent: (evt) => received.push(evt),
    })

    expect(received.map((e) => e.seq)).toEqual([1, 2])
    expect(mockConnect).not.toHaveBeenCalled()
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
          realtime: { mode: 'sse', channel: '/local' },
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
    expect(started.realtime.mode).toBe('sse')

    const [cancelUrl, cancelInit] = fetchMock.mock.calls[1] as [string, RequestInit]
    expect(cancelUrl).toBe(
      `${API}/v1/chat/threads/${threadId}/turns/${turnId}/cancel`,
    )
    expect(cancelInit.method).toBe('POST')
    expect(cancelled.status).toBe('cancelled')
  })
})