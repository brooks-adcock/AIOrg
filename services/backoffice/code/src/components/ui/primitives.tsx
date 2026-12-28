import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode, TdHTMLAttributes } from 'react'

import { cn } from '../../lib/utils'

export function Card({
  children,
  className,
  'data-testid': testId,
}: {
  children: ReactNode
  className?: string
  'data-testid'?: string
}) {
  return (
    <div
      data-testid={testId}
      className={cn(
        'rounded-lg border border-border bg-card text-card-foreground shadow-xs',
        className,
      )}
    >
      {children}
    </div>
  )
}

export function CardHeader({
  title,
  description,
  action,
}: {
  title: string
  description?: string
  action?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border px-4 py-3">
      <div>
        <h2 className="text-sm font-semibold text-foreground">{title}</h2>
        {description ? <p className="mt-0.5 text-xs text-muted-foreground">{description}</p> : null}
      </div>
      {action ? <div className="flex items-center gap-2">{action}</div> : null}
    </div>
  )
}

export function Button({
  variant = 'primary',
  size = 'md',
  className,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'destructive' | 'ghost'
  size?: 'sm' | 'md'
}) {
  const variantClasses = {
    primary: 'bg-primary text-primary-foreground hover:opacity-90 border-transparent',
    secondary: 'bg-secondary text-secondary-foreground hover:bg-accent border-border',
    destructive: 'bg-destructive text-destructive-foreground hover:opacity-90 border-transparent',
    ghost: 'bg-transparent text-foreground hover:bg-accent border-transparent',
  }[variant]
  const sizeClasses = size === 'sm' ? 'px-2.5 py-1 text-xs' : 'px-3 py-1.5 text-sm'
  return (
    <button
      {...props}
      className={cn(
        'inline-flex items-center justify-center gap-1.5 rounded-md border font-medium transition-colors',
        'disabled:pointer-events-none disabled:opacity-50',
        variantClasses,
        sizeClasses,
        className,
      )}
    />
  )
}

export function TextInput({
  className,
  ...props
}: InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      {...props}
      className={cn(
        'w-full rounded-md border border-input bg-background px-2.5 py-1.5 text-sm text-foreground',
        'placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        'disabled:opacity-50',
        className,
      )}
    />
  )
}

export function StatusBadge({ status }: { status: string }) {
  const tone =
    status === 'active'
      ? 'bg-status-succeeded/15 text-status-succeeded border-status-succeeded/30'
      : status === 'flagged_for_deletion'
        ? 'bg-status-pending/20 text-status-blocked border-status-pending/40'
        : 'bg-status-failed/15 text-status-failed border-status-failed/30'
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium capitalize',
        tone,
      )}
    >
      {status.replace(/_/g, ' ')}
    </span>
  )
}

export function TableShell({
  children,
  'data-testid': testId,
}: {
  children: ReactNode
  'data-testid'?: string
}) {
  return (
    <div data-testid={testId} className="overflow-x-auto">
      <table className="w-full border-collapse text-left text-sm">{children}</table>
    </div>
  )
}

export function Th({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <th
      className={cn(
        'border-b border-border bg-muted/40 px-3 py-2 text-xs font-medium text-muted-foreground whitespace-nowrap',
        className,
      )}
    >
      {children}
    </th>
  )
}

export function Td({
  children,
  className,
  ...rest
}: TdHTMLAttributes<HTMLTableCellElement> & { children: ReactNode }) {
  return (
    <td {...rest} className={cn('border-b border-border px-3 py-2 align-middle', className)}>
      {children}
    </td>
  )
}

export function KpiCard({
  label,
  value,
  sub,
}: {
  label: string
  value: string
  sub?: string
}) {
  return (
    <Card className="p-4">
      <div className="text-xs font-medium text-muted-foreground">{label}</div>
      <div className="mt-1.5 text-2xl font-semibold tracking-tight text-foreground">{value}</div>
      {sub ? <div className="mt-1 text-xs text-muted-foreground">{sub}</div> : null}
    </Card>
  )
}
