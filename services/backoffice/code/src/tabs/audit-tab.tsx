import { useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, Loader2, RefreshCw } from 'lucide-react'
import { Fragment, useState } from 'react'

import {
  Button,
  Card,
  CardHeader,
  TableShell,
  Td,
  TextInput,
  Th,
} from '../components/ui/primitives'
import { apiFetch, type AuditEntry } from '../lib/api'
import { formatDateTime } from '../lib/format'
import { cn } from '../lib/utils'

export function AuditTab({ staffEmail }: { staffEmail: string }) {
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [tenantFilter, setTenantFilter] = useState('')
  const trimmedTenantId = tenantFilter.trim()

  const auditQuery = useQuery({
    queryKey: ['backoffice', 'audit', staffEmail, trimmedTenantId],
    queryFn: () => {
      const qs = new URLSearchParams({ limit: '100' })
      if (trimmedTenantId) qs.set('target_tenant_id', trimmedTenantId)
      return apiFetch<{ entries: AuditEntry[] }>(`/v1/backoffice/audit-log?${qs}`, staffEmail)
    },
  })

  const entries = auditQuery.data?.entries ?? []

  return (
    <Card>
      <CardHeader
        title="Staff Audit Log"
        description="Immutable log of all rate, margin, balance, and tenant lifecycle mutations."
        action={
          <div className="flex flex-wrap items-center gap-2">
            <TextInput
              className="w-64 text-xs"
              placeholder="Filter by tenant UUID (optional)"
              value={tenantFilter}
              onChange={(e) => setTenantFilter(e.target.value)}
            />
            {trimmedTenantId ? (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setTenantFilter('')}
              >
                Clear
              </Button>
            ) : null}
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => void auditQuery.refetch()}
              disabled={auditQuery.isFetching}
            >
              <RefreshCw
                className={cn('h-3.5 w-3.5', auditQuery.isFetching && 'animate-spin')}
              />
              Refresh
            </Button>
          </div>
        }
      />

      {auditQuery.isLoading ? (
        <div className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
          Loading audit log…
        </div>
      ) : auditQuery.isError ? (
        <div className="p-4 text-sm text-destructive">{auditQuery.error.message}</div>
      ) : (
        <TableShell data-testid="backoffice-audit-table">
          <thead>
            <tr>
              <Th className="w-8"> </Th>
              <Th>Time</Th>
              <Th>Actor</Th>
              <Th>Action</Th>
              <Th>Target</Th>
              <Th>Reason</Th>
            </tr>
          </thead>
          <tbody>
            {entries.length === 0 ? (
              <tr>
                <Td colSpan={6} className="text-muted-foreground">
                  No audit entries match the current filter.
                </Td>
              </tr>
            ) : (
              entries.map((entry) => {
                const open = expandedId === entry.id
                return (
                  <Fragment key={entry.id}>
                    <tr
                      className="cursor-pointer hover:bg-muted/30"
                      onClick={() => setExpandedId(open ? null : entry.id)}
                    >
                      <Td>
                        {open ? (
                          <ChevronDown className="h-4 w-4 text-muted-foreground" />
                        ) : (
                          <ChevronRight className="h-4 w-4 text-muted-foreground" />
                        )}
                      </Td>
                      <Td className="text-xs text-muted-foreground whitespace-nowrap">
                        {formatDateTime(entry.created_at)}
                      </Td>
                      <Td className="text-xs">{entry.actor_id}</Td>
                      <Td className="font-mono text-xs">{entry.action}</Td>
                      <Td className="font-mono text-xs text-muted-foreground">
                        {entry.resource_id || entry.target_tenant_id || '—'}
                      </Td>
                      <Td className="text-xs">{entry.reason || '—'}</Td>
                    </tr>
                    {open ? (
                      <tr className="bg-muted/20">
                        <Td colSpan={6}>
                          <div className="grid gap-3 py-1 md:grid-cols-2">
                            <div>
                              <div className="mb-1 text-xs font-medium text-muted-foreground">
                                Before
                              </div>
                              <pre className="overflow-x-auto rounded border border-border bg-background p-2 font-mono text-xs">
                                {JSON.stringify(entry.before_state, null, 2)}
                              </pre>
                            </div>
                            <div>
                              <div className="mb-1 text-xs font-medium text-muted-foreground">
                                After
                              </div>
                              <pre className="overflow-x-auto rounded border border-border bg-background p-2 font-mono text-xs">
                                {JSON.stringify(entry.after_state, null, 2)}
                              </pre>
                            </div>
                          </div>
                        </Td>
                      </tr>
                    ) : null}
                  </Fragment>
                )
              })
            )}
          </tbody>
        </TableShell>
      )}
    </Card>
  )
}
