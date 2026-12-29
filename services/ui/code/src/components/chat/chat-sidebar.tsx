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
  ChevronDownIcon,
  HistoryIcon,
  Loader2Icon,
  PlusIcon,
  SendIcon,
  Trash2Icon,
  XIcon,
} from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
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

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

async function extractErrorDetail(res: Response): Promise<string> {
  try {
    const contentType = res.headers.get('content-type') ?? ''
    if (contentType.includes('application/json')) {
      const body = (await res.json()) as { detail?: unknown; message?: unknown }
      if (typeof body.detail === 'string' && body.detail.trim()) return body.detail
      if (typeof body.message === 'string' && body.message.trim()) return body.message
    } else {
      const text = (await res.text()).trim()
      if (text) return text.slice(0, 300)
    }
  } catch {
    // Fall back to HTTP status below.
  }
  return res.statusText ? `${res.status} ${res.statusText}` : `Request failed (${res.status})`
}

const CHAT_MODELS = [
  'claude-sonnet-4-6',
  'claude-opus-4-6',
  'gemini-2.5-pro',
  'gemini-2.5-flash',
] as const

type ChatModel = (typeof CHAT_MODELS)[number]

const EMPTY_PROMPTS = [
  'Summarize our org graph and flag stale nodes.',
  'What accounts are at revenue risk this quarter?',
  'Draft a new guidance context for onboarding SDRs.',
  'Show pipeline forecast highlights from reports.',
] as const

export interface ChatUiContext {
  active_view: string
  selected_node_id?: string | null
  selected_node_type?: 'agent' | 'context' | null
}

export interface ChatUiEffects {
  invalidate_keys?: string[]
  affected_node_ids?: string[]
  navigate?: {
    view?: string
    node_id?: string
    node_type?: 'agent' | 'context'
    title?: string
  } | null
}

export interface ChatSidebarProps {
  open: boolean
  onClose: () => void
  uiContext: ChatUiContext
  onUiEffects: (effects: ChatUiEffects) => void
  onOpenNode?: (node: { id: string; nodeType: 'agent' | 'context'; title?: string }) => void
  onNavigateView?: (view: string) => void
}

type ThreadSummary = {
  id: string
  title?: string
  model?: string
  saturation_pct?: number
  recommend_new_chat?: boolean
  context_tokens?: number
  updated_at?: string
}

type ToolCallRecord = {
  tool_call_id?: string
  name: string
  ok?: boolean
  summary?: string
  arguments?: Record<string, unknown>
  result?: unknown
}

type UiCardBase = {
  id: string
  kind: string
  title?: string
}

type SmeDraftReviewCard = UiCardBase & {
  kind: 'sme_draft_review'
  status: 'pending' | 'committed' | 'cancelled'
  assessment?: string
  advice?: string
  tool?: string
  arguments?: Record<string, unknown>
  matched_templates?: string[]
  commit_result?: {
    result?: { id?: string }
    [key: string]: unknown
  }
}

type EntityLinkCard = UiCardBase & {
  kind: 'entity_link'
  node_type: 'agent' | 'context'
  node_id: string
}

type UiCard = SmeDraftReviewCard | EntityLinkCard | (UiCardBase & Record<string, unknown>)

type ChatMessage = {
  id: string
  role: 'user' | 'assistant'
  content: string
  thinking_steps?: Array<{ text?: string }>
  tool_calls?: ToolCallRecord[]
  ui_cards?: UiCard[]
  ui_effects?: ChatUiEffects
}

type ReferencedThread = {
  id: string
  title: string
}

type LiveToolCall = {
  id: string
  name: string
  status: 'running' | 'done' | 'error'
  summary?: string
}

type UsageSnapshot = {
  context_tokens?: number
  context_window_tokens?: number
  saturation_pct?: number
  recommend_new_chat?: boolean
}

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

function threadLabel(thread: ThreadSummary | ReferencedThread | undefined, fallback = 'Chat') {
  const title = thread?.title?.trim()
  return title && title.length > 0 ? title : fallback
}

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

function thinkingSummary(thinkingSteps: Array<{ text?: string }>, toolCount: number) {
  const hasThinking = thinkingSteps.some((s) => (s.text ?? '').trim().length > 0)
  if (toolCount > 0) {
    return hasThinking
      ? `Thought & used ${toolCount} tool${toolCount === 1 ? '' : 's'}`
      : `Used ${toolCount} tool${toolCount === 1 ? '' : 's'}`
  }
  return hasThinking ? 'Thought for a moment' : 'Reasoning steps'
}

function SimpleMarkdown({ text }: { text: string }) {
  const blocks = useMemo(() => parseMarkdownBlocks(text), [text])

  return (
    <div className="space-y-2 text-sm leading-relaxed">
      {blocks.map((block, idx) => {
        if (block.type === 'code') {
          return (
            <pre
              key={idx}
              className="overflow-x-auto rounded-md border border-border bg-muted p-3 font-mono text-xs"
            >
              <code>{block.content}</code>
            </pre>
          )
        }
        if (block.type === 'h1') {
          return (
            <h3 key={idx} className="text-base font-semibold">
              {renderInline(block.content)}
            </h3>
          )
        }
        if (block.type === 'h2') {
          return (
            <h4 key={idx} className="text-sm font-semibold">
              {renderInline(block.content)}
            </h4>
          )
        }
        if (block.type === 'h3') {
          return (
            <h5 key={idx} className="text-sm font-medium">
              {renderInline(block.content)}
            </h5>
          )
        }
        if (block.type === 'ul') {
          return (
            <ul key={idx} className="list-disc space-y-1 pl-5">
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx}>{renderInline(item)}</li>
              ))}
            </ul>
          )
        }
        return (
          <p key={idx} className="whitespace-pre-wrap">
            {renderInline(block.content)}
          </p>
        )
      })}
    </div>
  )
}

type MarkdownBlock =
  | { type: 'p'; content: string }
  | { type: 'h1' | 'h2' | 'h3'; content: string }
  | { type: 'ul'; items: string[] }
  | { type: 'code'; content: string }

function parseMarkdownBlocks(source: string): MarkdownBlock[] {
  const lines = source.replace(/\r\n/g, '\n').split('\n')
  const blocks: MarkdownBlock[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i] ?? ''

    if (line.startsWith('```')) {
      i += 1
      const codeLines: string[] = []
      while (i < lines.length && !(lines[i] ?? '').startsWith('```')) {
        codeLines.push(lines[i] ?? '')
        i += 1
      }
      if (i < lines.length) i += 1
      blocks.push({ type: 'code', content: codeLines.join('\n') })
      continue
    }

    if (line.startsWith('### ')) {
      blocks.push({ type: 'h3', content: line.slice(4).trim() })
      i += 1
      continue
    }
    if (line.startsWith('## ')) {
      blocks.push({ type: 'h2', content: line.slice(3).trim() })
      i += 1
      continue
    }
    if (line.startsWith('# ')) {
      blocks.push({ type: 'h1', content: line.slice(2).trim() })
      i += 1
      continue
    }

    if (line.startsWith('- ') || line.startsWith('* ')) {
      const items: string[] = []
      while (
        i < lines.length &&
        ((lines[i] ?? '').startsWith('- ') || (lines[i] ?? '').startsWith('* '))
      ) {
        items.push((lines[i] ?? '').slice(2).trim())
        i += 1
      }
      blocks.push({ type: 'ul', items })
      continue
    }

    if (!line.trim()) {
      i += 1
      continue
    }

    const paraLines: string[] = [line]
    i += 1
    while (
      i < lines.length &&
      (lines[i] ?? '').trim() &&
      !(lines[i] ?? '').startsWith('#') &&
      !(lines[i] ?? '').startsWith('- ') &&
      !(lines[i] ?? '').startsWith('* ') &&
      !(lines[i] ?? '').startsWith('```')
    ) {
      paraLines.push(lines[i] ?? '')
      i += 1
    }
    blocks.push({ type: 'p', content: paraLines.join('\n') })
  }

  return blocks.length > 0 ? blocks : [{ type: 'p', content: source }]
}

function renderInline(text: string) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)
  return parts.map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**')) {
      return (
        <strong key={idx} className="font-semibold">
          {part.slice(2, -2)}
        </strong>
      )
    }
    if (part.startsWith('`') && part.endsWith('`')) {
      return (
        <code
          key={idx}
          className="rounded bg-muted px-1 py-0.5 font-mono text-xs text-foreground"
        >
          {part.slice(1, -1)}
        </code>
      )
    }
    return <span key={idx}>{part}</span>
  })
}

function ThinkingDisclosure({
  thinkingSteps,
  toolCalls,
  liveThinking,
  liveTools,
  streaming,
  hasAnswerText,
}: {
  thinkingSteps: Array<{ text?: string }>
  toolCalls: ToolCallRecord[]
  liveThinking?: string
  liveTools?: LiveToolCall[]
  streaming: boolean
  hasAnswerText: boolean
}) {
  const persistedTools = toolCalls ?? []
  const activeTools: LiveToolCall[] =
    liveTools ??
    persistedTools.map((tc) => ({
      id: tc.tool_call_id ?? tc.name,
      name: tc.name,
      status: tc.ok === false ? 'error' : 'done',
      summary: tc.summary,
    }))

  const thinkingTexts = [
    ...thinkingSteps.map((s) => s.text ?? '').filter(Boolean),
    ...(liveThinking ? [liveThinking] : []),
  ]
  const toolCount = activeTools.length
  const hasContent = thinkingTexts.length > 0 || toolCount > 0

  const defaultOpen = streaming && !hasAnswerText
  const [open, setOpen] = useState(defaultOpen)

  useEffect(() => {
    if (defaultOpen) {
      setOpen(true)
    } else if (hasAnswerText) {
      setOpen(false)
    }
  }, [defaultOpen, hasAnswerText])

  if (!hasContent) return null

  return (
    <div className="mb-2" data-state={open ? 'open' : 'closed'}>
      <button
        type="button"
        className="flex w-full items-center gap-1 rounded-md px-1 py-1 text-left text-xs text-muted-foreground hover:bg-muted/60"
        onClick={() => setOpen((v) => !v)}
      >
        <ChevronDownIcon
          className={cn('size-3 shrink-0 transition-transform', open && 'rotate-180')}
        />
        <span className="truncate">
          {thinkingSummary(
            thinkingTexts.map((t) => ({ text: t })),
            toolCount,
          )}
        </span>
      </button>
      {open ? (
        <div className="mt-1 space-y-2 rounded-md border border-border bg-muted/40 p-2 text-xs">
          {thinkingTexts.map((t, idx) => (
            <p key={idx} className="whitespace-pre-wrap text-muted-foreground">
              {t}
            </p>
          ))}
          {activeTools.length > 0 ? (
            <div className="space-y-1">
              {activeTools.map((tc) => (
                <div key={tc.id} className="flex flex-wrap items-center gap-1.5">
                  <Badge
                    variant={
                      tc.status === 'error'
                        ? 'destructive'
                        : tc.status === 'running'
                          ? 'secondary'
                          : 'outline'
                    }
                    className="font-normal"
                  >
                    {tc.name}
                    {tc.status === 'running' ? '…' : tc.status === 'error' ? ' failed' : ''}
                  </Badge>
                  {tc.summary ? (
                    <span className="text-muted-foreground">{tc.summary}</span>
                  ) : null}
                </div>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

function QuickActionCard({
  card,
  messageId,
  threadId,
  onUiEffects,
  onOpenNode,
  onCardUpdated,
}: {
  card: UiCard
  messageId: string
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

  async function confirm(decision: 'force' | 'cancel') {
    setBusy(true)
    setConfirmError(null)
    try {
      const res = await fetch(
        `${apiBase}/v1/chat/threads/${threadId}/confirm-draft`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            message_id: messageId,
            card_id: sme.id,
            decision,
          }),
        },
      )
      if (!res.ok) {
        let detail = `HTTP ${res.status}`
        try {
          const errBody = (await res.json()) as { detail?: string }
          if (errBody.detail) detail = errBody.detail
        } catch {
          // ignore non-JSON body
        }
        setConfirmError(detail)
        return
      }
      const data = (await res.json()) as {
        card?: SmeDraftReviewCard
        ui_effects?: ChatUiEffects
      }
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
                disabled={busy}
                onClick={() => void confirm('force')}
              >
                Commit Anyway (Force)
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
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
  const [model, setModel] = useState<ChatModel>('claude-sonnet-4-6')
  const [input, setInput] = useState('')
  const [referencedThreads, setReferencedThreads] = useState<ReferencedThread[]>([])
  const [refPickerOpen, setRefPickerOpen] = useState(false)
  const [usage, setUsage] = useState<UsageSnapshot | null>(null)
  const [streaming, setStreaming] = useState(false)
  const [streamingText, setStreamingText] = useState('')
  const [streamingThinking, setStreamingThinking] = useState('')
  const [streamingTools, setStreamingTools] = useState<LiveToolCall[]>([])
  const [streamingCards, setStreamingCards] = useState<UiCard[]>([])
  const [chatError, setChatError] = useState<string | null>(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const scrollAnchorRef = useRef<HTMLDivElement>(null)

  const saturationPct = useMemo(() => {
    if (typeof usage?.saturation_pct === 'number') return usage.saturation_pct
    const active = threads.find((t) => t.id === activeThreadId)
    if (typeof active?.saturation_pct === 'number') return active.saturation_pct
    return 0
  }, [usage, threads, activeThreadId])

  const recommendNewChat =
    usage?.recommend_new_chat === true || saturationPct >= 80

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
    const res = await fetch(`${apiBase}/v1/chat/threads`)
    if (!res.ok) return
    const data = (await res.json()) as { threads?: ThreadSummary[] }
    setThreads(data.threads ?? [])
  }, [])

  const loadThread = useCallback(async (threadId: string) => {
    const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}`)
    if (!res.ok) return
    const data = (await res.json()) as ThreadSummary & { messages?: ChatMessage[] }
    setActiveThreadId(threadId)
    setMessages(data.messages ?? [])
    if (data.model && CHAT_MODELS.includes(data.model as ChatModel)) {
      setModel(data.model as ChatModel)
    }
    setUsage({
      saturation_pct: data.saturation_pct,
      recommend_new_chat: data.recommend_new_chat,
      context_tokens: data.context_tokens,
    })
    setReferencedThreads([])
    setStreamingText('')
    setStreamingThinking('')
    setStreamingTools([])
    setStreamingCards([])
    setChatError(null)
  }, [])

  const createThread = useCallback(
    async (opts?: { parent_thread_id?: string; title?: string; refresh?: boolean }) => {
      const res = await fetch(`${apiBase}/v1/chat/threads`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model,
          title: opts?.title,
          parent_thread_id: opts?.parent_thread_id ?? undefined,
        }),
      })
      if (!res.ok) {
        throw new Error(await extractErrorDetail(res))
      }
      const thread = (await res.json()) as ThreadSummary
      setThreads((prev) => [thread, ...prev.filter((t) => t.id !== thread.id)])
      if (opts?.refresh !== false) {
        void refreshThreads()
      }
      return thread
    },
    [model, refreshThreads],
  )

  useEffect(() => {
    if (!open) return
    void refreshThreads()
  }, [open, refreshThreads])

  useEffect(() => {
    scrollToBottom()
  }, [messages, streamingText, streamingThinking, streamingCards, chatError, scrollToBottom])

  const startNewChat = useCallback(async () => {
    setMessages([])
    setReferencedThreads([])
    setUsage(null)
    setInput('')
    setStreamingText('')
    setStreamingThinking('')
    setStreamingTools([])
    setStreamingCards([])
    setChatError(null)
    try {
      const thread = await createThread()
      if (!thread?.id) return
      setActiveThreadId(thread.id)
      setUsage({
        saturation_pct: thread.saturation_pct,
        recommend_new_chat: thread.recommend_new_chat,
        context_tokens: thread.context_tokens,
      })
    } catch (err) {
      setChatError(err instanceof Error && err.message ? err.message : 'Failed to create chat thread.')
    }
  }, [createThread])

  const startNewChatFromSaturation = useCallback(async () => {
    if (!activeThreadId) {
      await startNewChat()
      return
    }
    const prev = threads.find((t) => t.id === activeThreadId)
    setChatError(null)
    try {
      const thread = await createThread({ parent_thread_id: activeThreadId })
      if (!thread?.id) return
      setActiveThreadId(thread.id)
      setMessages([])
      setStreamingText('')
      setStreamingThinking('')
      setStreamingTools([])
      setStreamingCards([])
      setReferencedThreads(prev ? [{ id: prev.id, title: threadLabel(prev) }] : [])
      setUsage({
        saturation_pct: thread.saturation_pct,
        recommend_new_chat: thread.recommend_new_chat,
        context_tokens: thread.context_tokens,
      })
    } catch (err) {
      setChatError(err instanceof Error && err.message ? err.message : 'Failed to create chat thread.')
    }
  }, [activeThreadId, createThread, startNewChat, threads])

  const deleteThread = useCallback(
    async (threadId: string) => {
      const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}`, {
        method: 'DELETE',
      })
      if (!res.ok) return
      setThreads((prev) => prev.filter((t) => t.id !== threadId))
      if (activeThreadId === threadId) {
        setActiveThreadId(null)
        setMessages([])
        setUsage(null)
        setChatError(null)
      }
      setReferencedThreads((prev) => prev.filter((t) => t.id !== threadId))
    },
    [activeThreadId],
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
      id: `local-user-${Date.now()}`,
      role: 'user',
      content: text,
    }
    setChatError(null)
    setMessages((prev) => [...prev, optimisticUser])
    setInput('')
    setStreaming(true)
    setStreamingText('')
    setStreamingThinking('')
    setStreamingTools([])
    setStreamingCards([])

    const referencedIds = referencedThreads.map((t) => t.id)

    try {
      let threadId = activeThreadId
      if (!threadId) {
        const created = await createThread({ refresh: false })
        if (!created?.id) {
          throw new Error('Failed to create chat thread.')
        }
        threadId = created.id
        setActiveThreadId(threadId)
      }

      const res = await fetch(`${apiBase}/v1/chat/threads/${threadId}/messages`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: text,
          model,
          stream: true,
          ui_context: uiContext,
          referenced_thread_ids: referencedIds,
        }),
      })

      if (!res.ok) {
        setChatError(await extractErrorDetail(res))
        setStreaming(false)
        return
      }
      if (!res.body) {
        setChatError('Empty response stream from server.')
        setStreaming(false)
        return
      }

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let doneMessage: ChatMessage | null = null
      let doneThread: ThreadSummary | null = null
      let streamError: string | null = null

      while (true) {
        const { value, done } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })

        let boundary = buffer.indexOf('\n\n')
        while (boundary !== -1) {
          const chunk = buffer.slice(0, boundary)
          buffer = buffer.slice(boundary + 2)
          boundary = buffer.indexOf('\n\n')

          for (const line of chunk.split('\n')) {
            if (!line.startsWith('data: ')) continue
            let evt: Record<string, unknown>
            try {
              evt = JSON.parse(line.slice(6)) as Record<string, unknown>
            } catch {
              continue
            }

            const type = String(evt.type ?? '')
            if (type === 'thinking_delta' && typeof evt.text === 'string') {
              const deltaText = evt.text
              setStreamingThinking((prev) => (prev ? `${prev}\n\n${deltaText}` : deltaText))
            } else if (type === 'tool_call_start') {
              const id = String(evt.tool_call_id ?? evt.name ?? '')
              const name = String(evt.name ?? 'tool')
              setStreamingTools((prev) => [
                ...prev.filter((t) => t.id !== id),
                { id, name, status: 'running' },
              ])
            } else if (type === 'tool_call_result') {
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
            } else if (type === 'ui_card' && evt.card && typeof evt.card === 'object') {
              const card = evt.card as UiCard
              setStreamingCards((prev) => [...prev, card])
            } else if (type === 'text_delta' && typeof evt.text === 'string') {
              setStreamingText((prev) => prev + evt.text)
            } else if (type === 'ui_effects' && evt.effects && typeof evt.effects === 'object') {
              handleUiEffects(evt.effects as ChatUiEffects)
            } else if (type === 'usage_snapshot' && evt.usage && typeof evt.usage === 'object') {
              setUsage(evt.usage as UsageSnapshot)
            } else if (type === 'error') {
              streamError =
                typeof evt.detail === 'string' && evt.detail.trim()
                  ? evt.detail
                  : 'Chat request failed.'
            } else if (type === 'done') {
              if (evt.message && typeof evt.message === 'object') {
                doneMessage = evt.message as ChatMessage
              }
              if (evt.thread && typeof evt.thread === 'object') {
                doneThread = evt.thread as ThreadSummary
              }
            }
          }
        }
      }

      setStreaming(false)
      setStreamingText('')
      setStreamingThinking('')
      setStreamingTools([])
      setStreamingCards([])

      if (streamError) {
        setChatError(streamError)
      } else if (doneMessage) {
        setReferencedThreads([])
        setMessages((prev) => {
          const withoutOptimisticDup = prev.filter(
            (m) => m.id !== optimisticUser.id || m.role !== 'user',
          )
          const withUser =
            withoutOptimisticDup.some((m) => m.role === 'user' && m.content === text)
              ? withoutOptimisticDup
              : [...withoutOptimisticDup, optimisticUser]
          return [...withUser, doneMessage as ChatMessage]
        })
      } else {
        setChatError('No reply received from assistant.')
      }

      if (doneThread) {
        setThreads((prev) => {
          const rest = prev.filter((t) => t.id !== doneThread?.id)
          return [doneThread as ThreadSummary, ...rest]
        })
        setUsage({
          saturation_pct: doneThread.saturation_pct,
          recommend_new_chat: doneThread.recommend_new_chat,
          context_tokens: doneThread.context_tokens,
        })
      } else if (!streamError) {
        void refreshThreads()
      }
    } catch (err) {
      setStreaming(false)
      setChatError(err instanceof Error && err.message ? err.message : 'Failed to send chat message.')
    }
  }, [
    activeThreadId,
    createThread,
    handleUiEffects,
    input,
    model,
    referencedThreads,
    refreshThreads,
    streaming,
    uiContext,
  ])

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
              <Button type="button" variant="outline" size="sm" className="h-8 max-w-28 truncate px-2 text-xs">
                {model.replace('claude-', '').replace('gemini-', '')}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuRadioGroup
                value={model}
                onValueChange={(v) => setModel(v as ChatModel)}
              >
                {CHAT_MODELS.map((m) => (
                  <DropdownMenuRadioItem key={m} value={m}>
                    {m}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </DropdownMenuContent>
          </DropdownMenu>
          <Button type="button" variant="ghost" size="icon-sm" aria-label="Close chat" onClick={onClose}>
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
            <Button type="button" size="sm" variant="secondary" onClick={() => void startNewChatFromSaturation()}>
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
                toolCalls={[]}
                liveThinking={streamingThinking}
                liveTools={streamingTools}
                streaming
                hasAnswerText={streamingText.length > 0}
              />
              {streamingText ? <SimpleMarkdown text={streamingText} /> : null}
              {streamingCards.map((card) => (
                <div key={card.id} className="mt-2">
                  <QuickActionCard
                    card={card}
                    messageId="streaming"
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