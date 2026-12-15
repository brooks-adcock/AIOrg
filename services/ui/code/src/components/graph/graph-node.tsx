import { Handle, Position, type Node, type NodeProps } from '@xyflow/react'
import {
  BotIcon,
  CompassIcon,
  FileTextIcon,
  FlagIcon,
  LayersIcon,
  PlugIcon,
  SparklesIcon,
  type LucideIcon,
} from 'lucide-react'

import { StatusBadge } from '@/components/graph/status-badge'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import {
  NODE_KIND_CLASS,
  NODE_KIND_LABEL,
  STATUS_HIGHLIGHT_CLASS,
  resolveStatusHighlightState,
  type CollectionMode,
  type GraphNodeData,
  type NodeKind,
} from '@/lib/graph-types'

const COLLECTION_MODE_LABEL: Record<CollectionMode, string> = {
  append_only: 'Append-only',
  keyed: 'Keyed',
}

export type GraphFlowNode = Node<GraphNodeData, 'graphNode'>

const KIND_ICON: Record<NodeKind, LucideIcon> = {
  document: FileTextIcon,
  guidance: CompassIcon,
  collection: LayersIcon,
  'agent-llm': BotIcon,
  'agent-specialist': SparklesIcon,
  connector: PlugIcon,
}

/**
 * Canonical custom React Flow node. Copy this shape for new node types:
 * a color accent from NODE_KIND_CLASS, left target + right source handles,
 * and an optional StatusBadge. No raw colors anywhere.
 */
export function GraphNodeCard({ data, selected }: NodeProps<GraphFlowNode>) {
  const kindClass = NODE_KIND_CLASS[data.kind]
  const Icon = KIND_ICON[data.kind]
  const openFlags = data.openFlagCount ?? 0
  const isRestricted = data.effectivePermission === 'minimum'
  const isStatusMode = data.displayMode === 'status'
  const statusState = resolveStatusHighlightState(data)
  const statusClass = STATUS_HIGHLIGHT_CLASS[statusState]
  const isDisabled = data.isEnabled === false || data.status === 'off'
  const effectiveStatus = isDisabled ? 'off' : data.status

  const hasPills =
    Boolean(effectiveStatus) ||
    openFlags > 0 ||
    (data.kind === 'collection' && Boolean(data.collectionMode)) ||
    Boolean(data.schemaRef) ||
    isRestricted

  return (
    <div
      className={cn(
        'w-56 rounded-lg border text-card-foreground shadow-sm transition-shadow hover:shadow-md',
        isStatusMode ? statusClass.card : cn('bg-card', kindClass.border, isDisabled && 'opacity-60'),
        selected && 'ring-2 ring-ring ring-offset-2 ring-offset-background',
      )}
      data-highlight-state={isStatusMode ? statusState : undefined}
    >
      {data.kind !== 'guidance' ? (
        <Handle type="target" position={Position.Left} className="!size-2 !border-background !bg-muted-foreground" />
      ) : null}

      <div className="flex items-center gap-2 border-b border-border px-3 py-2">
        <span
          className={cn(
            'grid size-6 shrink-0 place-items-center rounded-md',
            isStatusMode ? statusClass.iconWrap : cn('bg-muted', kindClass.text),
          )}
        >
          <Icon className="size-3.5" />
        </span>
        <span
          className={cn(
            'min-w-0 flex-1 truncate text-xs font-semibold uppercase tracking-wide',
            isStatusMode ? statusClass.label : kindClass.text,
          )}
        >
          {NODE_KIND_LABEL[data.kind]}
        </span>
      </div>

      <div className="space-y-1 px-3 py-2.5">
        <p className="text-sm font-medium leading-tight">{data.title}</p>
        {data.subtitle ? (
          <p className="text-xs text-muted-foreground leading-snug">{data.subtitle}</p>
        ) : null}
        {hasPills ? (
          <div className="flex flex-wrap items-center gap-1.5 pt-1">
            {effectiveStatus ? <StatusBadge status={effectiveStatus} /> : null}
            {openFlags > 0 ? (
              <Badge variant="destructive" className="gap-0.5 px-1.5 py-0 text-xs">
                <FlagIcon className="size-3" />
                {openFlags}
              </Badge>
            ) : null}
            {data.kind === 'collection' && data.collectionMode ? (
              <Badge variant="outline" className="px-1.5 py-0 text-xs font-normal">
                {COLLECTION_MODE_LABEL[data.collectionMode]}
              </Badge>
            ) : null}
            {data.schemaRef ? (
              <Badge variant="secondary" className="px-1.5 py-0 text-xs">
                Structured
              </Badge>
            ) : null}
            {isRestricted ? (
              <Badge variant="outline" className="px-1.5 py-0 text-xs font-normal text-muted-foreground">
                Restricted
              </Badge>
            ) : null}
          </div>
        ) : null}
      </div>

      <Handle type="source" position={Position.Right} className="!size-2 !border-background !bg-muted-foreground" />
    </div>
  )
}