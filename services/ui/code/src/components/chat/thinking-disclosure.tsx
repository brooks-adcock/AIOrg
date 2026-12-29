import { useState } from 'react'
import { ChevronDownIcon } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'

import type { LiveToolCall, ToolCallRecord } from './chat-types'

function thinkingSummary(hasThinking: boolean, toolCount: number): string {
  if (toolCount > 0) {
    return hasThinking
      ? `Thought & used ${toolCount} tool${toolCount === 1 ? '' : 's'}`
      : `Used ${toolCount} tool${toolCount === 1 ? '' : 's'}`
  }
  return hasThinking ? 'Thought for a moment' : 'Reasoning steps'
}

export function ThinkingDisclosure({
  thinkingSteps,
  toolCalls,
  liveTools,
  streaming,
  hasAnswerText,
}: {
  thinkingSteps: Array<{ text?: string }>
  toolCalls?: ToolCallRecord[]
  liveTools?: LiveToolCall[]
  streaming: boolean
  hasAnswerText: boolean
}) {
  const activeTools: LiveToolCall[] =
    liveTools ??
    (toolCalls ?? []).map((tc) => ({
      id: tc.tool_call_id ?? tc.name,
      name: tc.name,
      status: tc.ok === false ? 'error' : 'done',
      summary: tc.summary,
    }))

  const thinkingTexts = thinkingSteps.map((s) => (s.text ?? '').trim()).filter(Boolean)
  const toolCount = activeTools.length
  const hasContent = thinkingTexts.length > 0 || toolCount > 0

  const autoOpen = streaming && !hasAnswerText
  const [toggleState, setToggleState] = useState<{
    forAutoOpen: boolean
    open: boolean
  } | null>(null)

  const open =
    toggleState && toggleState.forAutoOpen === autoOpen ? toggleState.open : autoOpen

  if (!hasContent) return null

  return (
    <div className="mb-2" data-state={open ? 'open' : 'closed'}>
      <button
        type="button"
        className="flex w-full items-center gap-1 rounded-md px-1 py-1 text-left text-xs text-muted-foreground hover:bg-muted/60"
        onClick={() => setToggleState({ forAutoOpen: autoOpen, open: !open })}
      >
        <ChevronDownIcon
          className={cn('size-3 shrink-0 transition-transform', open && 'rotate-180')}
        />
        <span className="truncate">
          {thinkingSummary(thinkingTexts.length > 0, toolCount)}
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
