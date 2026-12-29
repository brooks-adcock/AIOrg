import { apiBase, parseApiError } from '@/lib/api'

import type {
  ChatMessage,
  ChatModelOption,
  ChatStreamEvent,
  ChatUiContext,
  ChatUiEffects,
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
): Promise<ThreadSummary & { messages?: ChatMessage[] }> {
  const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}`, { signal })
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as ThreadSummary & { messages?: ChatMessage[] }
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
