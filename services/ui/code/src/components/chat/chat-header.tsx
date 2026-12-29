import { HistoryIcon, PlusIcon, Trash2Icon, XIcon } from 'lucide-react'

import { Button } from '@/components/ui/button'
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
import { cn } from '@/lib/utils'

import { threadLabel, type ThreadSummary } from './chat-types'

export function ChatHeader({
  threads,
  activeThreadId,
  model,
  availableModels,
  saturationPct,
  recommendNewChat,
  historyOpen,
  onHistoryOpenChange,
  onStartNewChat,
  onLoadThread,
  onDeleteThread,
  onModelChange,
  onClose,
  onStartNewChatFromSaturation,
}: {
  threads: ThreadSummary[]
  activeThreadId: string | null
  model: string
  availableModels: string[]
  saturationPct: number
  recommendNewChat: boolean
  historyOpen: boolean
  onHistoryOpenChange: (open: boolean) => void
  onStartNewChat: () => void
  onLoadThread: (threadId: string) => void
  onDeleteThread: (threadId: string) => void
  onModelChange: (model: string) => void
  onClose: () => void
  onStartNewChatFromSaturation: () => void
}) {
  return (
    <header className="flex shrink-0 flex-col gap-2 border-b border-border px-3 py-2">
      <div className="flex items-center gap-1">
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">AIOrg Assistant</h2>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label="New chat"
          onClick={onStartNewChat}
        >
          <PlusIcon />
        </Button>
        <DropdownMenu open={historyOpen} onOpenChange={onHistoryOpenChange}>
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
                    onLoadThread(thread.id)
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
                      onDeleteThread(thread.id)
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
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-8 max-w-28 truncate px-2 text-xs"
            >
              {model.replace('claude-', '').replace('gemini-', '')}
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuRadioGroup value={model} onValueChange={onModelChange}>
              {availableModels.map((m) => (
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
          <Button type="button" size="sm" variant="secondary" onClick={onStartNewChatFromSaturation}>
            Start New Chat
          </Button>
        </div>
      ) : null}
    </header>
  )
}