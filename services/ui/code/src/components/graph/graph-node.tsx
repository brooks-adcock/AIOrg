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
  const isDisabled = data.isEnabled === false
  const isRestricted = data.effectivePermission === 'minimum'

  return (
    <div
      className={cn(
        'w-56 rounded-lg border bg-card text-card-foreground shadow-sm transition-shadow',
        'hover:shadow-md',
        kindClass.border,
        isDisabled && 'opacity-60',
        selected && 'ring-2 ring-ring ring-offset-2 ring-offset-background',
      )}
    >
      {data.kind !== 'guidance' ? (
        <Handle type="target" position={Position.Left} className="!size-2 !border-background !bg-muted-foreground" />
      ) : null}

      <div className="flex items-center gap-2 border-b border-border px-3 py-2">
        <span className={cn('grid size-6 place-items-center rounded-md bg-muted', kindClass.text)}>
          <Icon className="size-3.5" />
        </span>
        <span className={cn('min-w-0 flex-1 text-xs font-semibold uppercase tracking-wide', kindClass.text)}>
          {NODE_KIND_LABEL[data.kind]}
        </span>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1">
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
          {isDisabled ? (
            <Badge variant="outline" className="px-1.5 py-0 text-xs font-normal">
              Off
            </Badge>
          ) : null}
          {data.schemaRef ? (
            <Badge variant="secondary" className="px-1.5 py-0 text-xs">
              Structured
            </Badge>
          ) : null}
        </div>
      </div>

      <div className="space-y-1 px-3 py-2.5">
        <p className="text-sm font-medium leading-tight">{data.title}</p>
        {isRestricted ? (
          <Badge variant="outline" className="mt-0.5 px-1.5 py-0 text-xs font-normal text-muted-foreground">
            Restricted
          </Badge>
        ) : null}
        {data.subtitle ? (
          <p className="text-xs text-muted-foreground leading-snug">{data.subtitle}</p>
        ) : null}
        {data.status ? <StatusBadge status={data.status} className="mt-1.5" /> : null}
      </div>

      <Handle type="source" position={Position.Right} className="!size-2 !border-background !bg-muted-foreground" />
    </div>
  )
}
