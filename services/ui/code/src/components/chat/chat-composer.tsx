import { AtSignIcon, Loader2Icon, SendIcon, SquareIcon, XIcon } from 'lucide-react'
import type { KeyboardEvent } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Textarea } from '@/components/ui/textarea'

import { threadLabel, type ReferencedThread, type ThreadSummary } from './chat-types'

export function ChatComposer({
  input,
  onInputChange,
  onSend,
  onStop,
  streaming,
  activeTurnId,
  cancelling,
  referencedThreads,
  refPickerOpen,
  onRefPickerOpenChange,
  threads,
  activeThreadId,
  onAttachReferencedThread,
  onRemoveReferencedThread,
}: {
  input: string
  onInputChange: (value: string) => void
  onSend: () => void
  onStop: () => void
  streaming: boolean
  activeTurnId: string | null
  cancelling: boolean
  referencedThreads: ReferencedThread[]
  refPickerOpen: boolean
  onRefPickerOpenChange: (open: boolean) => void
  threads: ThreadSummary[]
  activeThreadId: string | null
  onAttachReferencedThread: (thread: ThreadSummary) => void
  onRemoveReferencedThread: (id: string) => void
}) {
  function onComposerKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      onSend()
    }
  }

  return (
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
                onClick={() => onRemoveReferencedThread(ref.id)}
              >
                <XIcon className="size-3" />
              </button>
            </Badge>
          ))}
        </div>
      ) : null}

      <div className="mb-2 flex items-center gap-2">
        <DropdownMenu open={refPickerOpen} onOpenChange={onRefPickerOpenChange}>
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
                      onAttachReferencedThread(thread)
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
          onChange={(e) => onInputChange(e.target.value)}
          onKeyDown={onComposerKeyDown}
          rows={2}
          className="min-h-0 resize-none text-sm"
          disabled={streaming}
        />
        {streaming && activeTurnId ? (
          <Button
            type="button"
            size="icon"
            variant="destructive"
            data-testid="chat-stop-btn"
            aria-label="Stop response"
            disabled={cancelling}
            onClick={onStop}
          >
            {cancelling ? <Loader2Icon className="animate-spin" /> : <SquareIcon />}
          </Button>
        ) : (
          <Button
            type="button"
            size="icon"
            data-testid="chat-send-btn"
            aria-label="Send message"
            disabled={streaming || !input.trim()}
            onClick={onSend}
          >
            {streaming ? <Loader2Icon className="animate-spin" /> : <SendIcon />}
          </Button>
        )}
      </div>
    </footer>
  )
}