import { cn } from '@/lib/utils'
import { STATUS_DOT, STATUS_LABEL, type RunStatus } from '@/lib/graph-types'

/**
 * Run-status pill. The color dot is driven entirely by --status-* tokens,
 * so adding a new status means adding a token + a map entry, never a hex.
 */
export function StatusBadge({ status, className }: { status: RunStatus; className?: string }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-full border border-border bg-card',
        'px-2 py-0.5 text-xs font-medium text-card-foreground',
        className,
      )}
    >
      <span
        className={cn('size-1.5 rounded-full', STATUS_DOT[status], status === 'running' && 'animate-pulse')}
      />
      {STATUS_LABEL[status]}
    </span>
  )
}
