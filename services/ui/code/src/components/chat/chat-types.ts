export const DEFAULT_CHAT_MODEL = 'claude-sonnet-4-6'

export interface ChatModelOption {
  id: string
  label?: string
  provider?: string
}

export interface ChatUiContext {
  active_view: string
  selected_node_id?: string | null
  selected_node_type?: 'agent' | 'context' | null
}

export interface AffectedNodeRef {
  node_type: 'agent' | 'context'
  node_id: string
  title?: string
}

export interface ChatUiEffects {
  invalidate_keys?: string[]
  affected_node_ids?: AffectedNodeRef[]
  navigate?: {
    view?: string
    node_id?: string
    node_type?: 'agent' | 'context'
    title?: string
    open_drawer?: boolean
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

export interface ThreadSummary {
  id: string
  title?: string
  model?: string
  saturation_pct?: number
  recommend_new_chat?: boolean
  context_tokens?: number
  updated_at?: string
}

export interface ToolCallRecord {
  tool_call_id?: string
  name: string
  ok?: boolean
  summary?: string
  arguments?: Record<string, unknown>
}

export interface UiCardBase {
  id: string
  kind: string
  title?: string
}

export type SmeDraftReviewCard = UiCardBase & {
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

export type EntityLinkCard = UiCardBase & {
  kind: 'entity_link'
  node_type: 'agent' | 'context'
  node_id: string
}

export type UiCard =
  | SmeDraftReviewCard
  | EntityLinkCard
  | (UiCardBase & Record<string, unknown>)

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  thinking_steps?: Array<{ text?: string }>
  tool_calls?: ToolCallRecord[]
  ui_cards?: UiCard[]
  ui_effects?: ChatUiEffects
}

export interface ReferencedThread {
  id: string
  title: string
}

export interface LiveToolCall {
  id: string
  name: string
  status: 'running' | 'done' | 'error'
  summary?: string
}

export interface UsageSnapshot {
  context_tokens?: number
  context_window_tokens?: number
  saturation_pct?: number
  recommend_new_chat?: boolean
}

export type ChatStreamEvent =
  | { type: 'thinking_delta'; text: string }
  | { type: 'tool_call_start'; tool_call_id?: string; name?: string }
  | { type: 'tool_call_result'; tool_call_id?: string; name?: string; ok?: boolean; summary?: string }
  | { type: 'ui_card'; card: UiCard }
  | { type: 'text_delta'; text: string }
  | { type: 'ui_effects'; effects: ChatUiEffects }
  | { type: 'usage_snapshot'; usage: UsageSnapshot }
  | { type: 'error'; detail?: string }
  | { type: 'done'; message?: ChatMessage; thread?: ThreadSummary }

export function threadLabel(
  thread: ThreadSummary | ReferencedThread | undefined,
  fallback = 'Chat',
): string {
  const title = thread?.title?.trim()
  return title && title.length > 0 ? title : fallback
}
