import { useMemo, useState, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { MapPinIcon, PlayIcon, SquareIcon } from 'lucide-react'
import { toast } from 'sonner'

import type { SelectedGraphNode } from '@/components/graph/node-drawer'
import { StatusBadge } from '@/components/graph/status-badge'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import {
  departmentLabel,
  NODE_KIND_LABEL,
  sortDepartments,
  type NodeKind,
  type PermissionLevel,
  type RunStatus,
} from '@/lib/graph-types'
import { cn } from '@/lib/utils'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

const selectClassName =
  'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50'

type FlagRow = {
  id: string
  agent_id: string | null
  context_id: string | null
  concern: string
  suggested_template_ref: string | null
  author_type: 'agent' | 'human'
  author_id: string
  addressed: boolean
  addressed_by: string | null
  addressed_at: string | null
  created_at: string
  node_type: 'agent' | 'context'
  node_title: string | null
  kind: NodeKind | null
  department: string | null
}

type SupervisorSummary = {
  id: string
  slug: string
  name: string
  description: string
  department: string
  is_enabled: boolean
  status: RunStatus
  effective_permission: PermissionLevel
  open_flag_count: number
  addressed_flag_count: number
  latest_run: {
    id: string
    status: RunStatus
    trigger_reason: string
    summary: string | null
    input_tokens: number
    output_tokens: number
    cost_usd: string
    started_at: string | null
    finished_at: string | null
    created_at: string
  } | null
  usage: {
    run_count: number
    input_tokens: number
    output_tokens: number
    total_tokens: number
    total_cost_usd: string
  }
}

type FlagsResponse = {
  flags: FlagRow[]
  supervisor: SupervisorSummary | null
}

type StatusFilter = 'open' | 'addressed' | 'all'
type AuthorFilter = 'all' | 'supervisor' | 'human'

async function parseApiError(res: Response): Promise<string> {
  try {
    const data = (await res.json()) as { detail?: string; error?: string }
    return data.detail || data.error || `HTTP ${res.status}`
  } catch {
    return `HTTP ${res.status}`
  }
}

async function fetchFlags(): Promise<FlagsResponse> {
  const res = await fetch(`${apiBase}/v1/flags`)
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as FlagsResponse
}

function queryErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

export function RedFlagsView({ onOpenNode }: { onOpenNode: (node: SelectedGraphNode) => void }) {
  const queryClient = useQueryClient()
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('open')
  const [departmentFilter, setDepartmentFilter] = useState<string>('all')
  const [authorFilter, setAuthorFilter] = useState<AuthorFilter>('all')
  const [actionBusy, setActionBusy] = useState(false)

  const flagsQuery = useQuery({
    queryKey: ['flags'],
    queryFn: fetchFlags,
    refetchInterval: (query) => {
      const status = query.state.data?.supervisor?.status
      if (status === 'pending' || status === 'running') return 5000
      return 10000
    },
  })

  const flags = useMemo(() => flagsQuery.data?.flags ?? [], [flagsQuery.data?.flags])
  const supervisor = flagsQuery.data?.supervisor ?? null

  const departments = useMemo(() => {
    const raw = flags
      .map((f) => f.department?.trim().toLowerCase())
      .filter((d): d is string => Boolean(d))
    return sortDepartments(raw)
  }, [flags])

  const filteredFlags = useMemo(() => {
    return flags.filter((flag) => {
      if (statusFilter === 'open' && flag.addressed) return false
      if (statusFilter === 'addressed' && !flag.addressed) return false
      if (departmentFilter !== 'all') {
        const dept = (flag.department ?? '').trim().toLowerCase()
        if (dept !== departmentFilter) return false
      }
      if (authorFilter === 'supervisor') {
        if (!(flag.author_type === 'agent' && flag.author_id === 'agent-supervisor')) return false
      }
      if (authorFilter === 'human' && flag.author_type !== 'human') return false
      return true
    })
  }, [flags, statusFilter, departmentFilter, authorFilter])

  async function invalidateFlagsAndGraph() {
    await queryClient.invalidateQueries({ queryKey: ['flags'] })
    await queryClient.invalidateQueries({ queryKey: ['graph'] })
  }

  async function handleRunNow() {
    if (!supervisor) return
    setActionBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/agents/${supervisor.id}/run`, { method: 'POST' })
      if (!res.ok) {
        toast.error(await parseApiError(res))
        return
      }
      toast.success('Supervisor run queued')
      await invalidateFlagsAndGraph()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setActionBusy(false)
    }
  }

  async function handleStop() {
    if (!supervisor) return
    setActionBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/agents/${supervisor.id}/stop`, { method: 'POST' })
      if (!res.ok) {
        toast.error(await parseApiError(res))
        return
      }
      toast.success('Supervisor run stopped')
      await invalidateFlagsAndGraph()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setActionBusy(false)
    }
  }

  async function handleToggleEnabled() {
    if (!supervisor) return
    setActionBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/agents/${supervisor.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ is_enabled: !supervisor.is_enabled }),
      })
      if (!res.ok) {
        toast.error(await parseApiError(res))
        return
      }
      toast.success(supervisor.is_enabled ? 'Supervisor turned off' : 'Supervisor turned on')
      await invalidateFlagsAndGraph()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setActionBusy(false)
    }
  }

  async function handleToggleFlagAddressed(flag: FlagRow) {
    setActionBusy(true)
    try {
      const res = await fetch(`${apiBase}/v1/flags/${flag.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ addressed: !flag.addressed }),
      })
      if (!res.ok) {
        toast.error(await parseApiError(res))
        return
      }
      toast.success(flag.addressed ? 'Flag reopened' : 'Flag marked addressed')
      await invalidateFlagsAndGraph()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err))
    } finally {
      setActionBusy(false)
    }
  }

  function openFlagNode(flag: FlagRow) {
    const id = flag.agent_id ?? flag.context_id
    if (!id) return
    const kind =
      flag.kind ?? (flag.node_type === 'agent' ? ('agent-llm' as NodeKind) : ('document' as NodeKind))
    onOpenNode({
      id,
      nodeType: flag.node_type,
      kind,
      title: flag.node_title || 'Node',
      department: flag.department ?? undefined,
    })
  }

  const canRun =
    supervisor?.is_enabled &&
    (supervisor.effective_permission === 'edit' || supervisor.effective_permission === 'admin')
  const canAdmin = supervisor?.effective_permission === 'admin'
  const supervisorActive =
    supervisor?.status === 'pending' || supervisor?.status === 'running'

  const loadError = flagsQuery.error ? queryErrorMessage(flagsQuery.error) : null

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ScrollArea className="h-full">
        <div className="space-y-6 p-6">
          {flagsQuery.isLoading ? (
            <Skeleton className="h-48 w-full rounded-lg" />
          ) : (
            <Card data-testid="supervisor-status-card">
              <CardHeader className="border-b border-border">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <CardTitle className="text-base">Agent Supervisor</CardTitle>
                      <Badge variant="outline">Specialist</Badge>
                      {supervisor ? (
                        <StatusBadge
                          status={supervisor.is_enabled ? supervisor.status : 'off'}
                        />
                      ) : null}
                    </div>
                    <CardDescription>
                      {supervisor?.description ??
                        'Continuous supervision agent is not configured for this tenant.'}
                    </CardDescription>
                  </div>
                  {supervisor ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        data-testid="supervisor-run-now-btn"
                        disabled={actionBusy || !canRun}
                        onClick={() => void handleRunNow()}
                      >
                        <PlayIcon className="mr-1.5 size-3.5" />
                        Run now
                      </Button>
                      {supervisorActive ? (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          data-testid="supervisor-stop-btn"
                          disabled={actionBusy}
                          onClick={() => void handleStop()}
                        >
                          <SquareIcon className="mr-1.5 size-3.5" />
                          Stop
                        </Button>
                      ) : null}
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        data-testid="supervisor-toggle-enabled-btn"
                        disabled={actionBusy || !canAdmin}
                        onClick={() => void handleToggleEnabled()}
                      >
                        {supervisor.is_enabled ? 'Turn off' : 'Turn on'}
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        data-testid="supervisor-open-drawer-btn"
                        onClick={() =>
                          onOpenNode({
                            id: supervisor.id,
                            nodeType: 'agent',
                            kind: 'agent-specialist',
                            title: supervisor.name,
                            slug: supervisor.slug,
                            department: supervisor.department,
                          })
                        }
                      >
                        Inspect in Drawer
                      </Button>
                    </div>
                  ) : null}
                </div>
              </CardHeader>
              {supervisor ? (
                <CardContent className="pt-4">
                  <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                    <TelemetryCell
                      label="Open Red Flags"
                      value={String(supervisor.open_flag_count)}
                    />
                    <TelemetryCell
                      label="Last Run Summary"
                      value={supervisor.latest_run?.summary || 'No runs yet'}
                    />
                    <TelemetryCell
                      label="Supervision Tokens"
                      value={
                        <span data-testid="supervisor-total-tokens">
                          {supervisor.usage.total_tokens.toLocaleString()}
                        </span>
                      }
                    />
                    <TelemetryCell
                      label="Supervision Spend"
                      value={
                        <span data-testid="supervisor-total-cost">
                          ${Number(supervisor.usage.total_cost_usd || 0).toFixed(4)}
                          <span className="mt-0.5 block text-xs font-normal text-muted-foreground">
                            {supervisor.usage.run_count} run(s)
                          </span>
                        </span>
                      }
                    />
                  </div>
                </CardContent>
              ) : null}
            </Card>
          )}

          {loadError ? <p className="text-sm text-destructive">{loadError}</p> : null}

          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                size="sm"
                variant={statusFilter === 'open' ? 'secondary' : 'outline'}
                data-testid="flags-filter-open"
                onClick={() => setStatusFilter('open')}
              >
                Open
              </Button>
              <Button
                type="button"
                size="sm"
                variant={statusFilter === 'addressed' ? 'secondary' : 'outline'}
                data-testid="flags-filter-addressed"
                onClick={() => setStatusFilter('addressed')}
              >
                Addressed
              </Button>
              <Button
                type="button"
                size="sm"
                variant={statusFilter === 'all' ? 'secondary' : 'outline'}
                data-testid="flags-filter-all"
                onClick={() => setStatusFilter('all')}
              >
                All
              </Button>
              <Separator orientation="vertical" className="mx-1 hidden h-6 sm:block" />
              <select
                data-testid="flags-filter-department"
                className={cn(selectClassName, 'w-auto min-w-40')}
                value={departmentFilter}
                onChange={(e) => setDepartmentFilter(e.target.value)}
              >
                <option value="all">All departments</option>
                {departments.map((dept) => (
                  <option key={dept} value={dept}>
                    {departmentLabel(dept)}
                  </option>
                ))}
              </select>
              <select
                data-testid="flags-filter-author"
                className={cn(selectClassName, 'w-auto min-w-40')}
                value={authorFilter}
                onChange={(e) => setAuthorFilter(e.target.value as AuthorFilter)}
              >
                <option value="all">All authors</option>
                <option value="supervisor">Agent Supervisor</option>
                <option value="human">Humans</option>
              </select>
            </div>

            {flagsQuery.isLoading ? (
              <p className="text-sm text-muted-foreground">Loading red flags…</p>
            ) : filteredFlags.length === 0 ? (
              <p className="text-sm text-muted-foreground">No flags match the current filters.</p>
            ) : (
              <div className="space-y-3">
                {filteredFlags.map((flag) => {
                  const kind =
                    flag.kind ??
                    (flag.node_type === 'agent'
                      ? ('agent-llm' as NodeKind)
                      : ('document' as NodeKind))
                  return (
                    <Card key={flag.id} data-testid="red-flag-card">
                      <CardContent className="space-y-3 p-4">
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge
                              variant={flag.addressed ? 'secondary' : 'destructive'}
                              className="text-xs"
                            >
                              {flag.addressed ? 'Addressed' : 'Open'}
                            </Badge>
                            <Badge variant="outline" className="text-xs">
                              {flag.node_title || 'Unknown node'}
                              {flag.department
                                ? ` · ${departmentLabel(flag.department)}`
                                : ''}{' '}
                              · {NODE_KIND_LABEL[kind]}
                            </Badge>
                            <span className="text-xs text-muted-foreground">
                              {flag.author_type}:{flag.author_id}
                            </span>
                            {flag.suggested_template_ref ? (
                              <Badge variant="outline" className="text-xs">
                                suggests {flag.suggested_template_ref}
                              </Badge>
                            ) : null}
                          </div>
                        </div>
                        <p className="text-sm">{flag.concern}</p>
                        <div className="flex flex-wrap gap-2">
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            data-testid="flag-open-node-btn"
                            onClick={() => openFlagNode(flag)}
                          >
                            <MapPinIcon className="mr-1.5 size-3.5" />
                            Open on Map
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            data-testid="flag-toggle-addressed-btn"
                            disabled={actionBusy}
                            onClick={() => void handleToggleFlagAddressed(flag)}
                          >
                            {flag.addressed ? 'Reopen' : 'Mark addressed'}
                          </Button>
                        </div>
                      </CardContent>
                    </Card>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      </ScrollArea>
    </div>
  )
}

function TelemetryCell({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="rounded-md border border-border p-3">
      <p className="text-xs text-muted-foreground">{label}</p>
      <div className="mt-1 text-sm font-medium">{value}</div>
    </div>
  )
}