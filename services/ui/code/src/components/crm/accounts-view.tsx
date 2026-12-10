import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { PlusIcon, SearchIcon } from 'lucide-react'

import { AccountDrawer } from '@/components/crm/account-drawer'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { cn } from '@/lib/utils'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

export type LifecycleStage = 'prospect' | 'customer' | 'churned' | 'disqualified'
export type CommercialSource = 'aiorg' | 'salesforce'

export interface AccountSummary {
  context_id: string
  path: string
  name: string
  domain: string | null
  lifecycle_stage: LifecycleStage
  owner: string | null
  arr_cents: number
  renewal_date: string | null
  commercial_source: CommercialSource
  relationship_status: string
  health_score: number | null
  next_step: string
  summary: string
  open_pipeline_cents: number
  weighted_pipeline_cents: number
  open_opportunity_count: number
  contact_count: number
  updated_at: string
}

type AccountsListResponse = {
  accounts: AccountSummary[]
  totals: {
    total_arr_cents: number
    open_pipeline_cents: number
    weighted_pipeline_cents: number
    account_count: number
    open_opportunity_count: number
  }
}

export type RevenueImpactItem = {
  source_context_id: string
  source_title: string
  source_path: string
  arr_at_risk_cents: number
  open_pipeline_cents: number
  weighted_pipeline_cents: number
  account_count: number
  opportunity_count: number
  account_ids: string[]
  opportunity_ids: string[]
}

const LIFECYCLE_LABEL: Record<LifecycleStage, string> = {
  prospect: 'Prospect',
  customer: 'Customer',
  churned: 'Churned',
  disqualified: 'Disqualified',
}

const LIFECYCLE_FILTERS: Array<LifecycleStage | 'all'> = [
  'all',
  'prospect',
  'customer',
  'churned',
  'disqualified',
]

export function formatUsdCents(cents: number): string {
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  }).format(cents / 100)
}

function formatDate(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

async function fetchAccounts(): Promise<AccountsListResponse> {
  const res = await fetch(`${apiBase}/v1/crm/accounts`)
  const data = (await res.json()) as AccountsListResponse & { detail?: string }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
  return data
}

async function fetchRevenueImpact(): Promise<{ items: RevenueImpactItem[] }> {
  const res = await fetch(`${apiBase}/v1/crm/revenue-impact`)
  const data = (await res.json()) as { items: RevenueImpactItem[]; detail?: string }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
  return data
}

export function AccountsView() {
  const queryClient = useQueryClient()
  const [search, setSearch] = useState('')
  const [lifecycleFilter, setLifecycleFilter] = useState<LifecycleStage | 'all'>('all')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)
  const [newName, setNewName] = useState('')
  const [newDomain, setNewDomain] = useState('')
  const [newLifecycle, setNewLifecycle] = useState<LifecycleStage>('prospect')
  const [newOwner, setNewOwner] = useState('')
  const [newArrDollars, setNewArrDollars] = useState('')

  const accountsQuery = useQuery({ queryKey: ['crm', 'accounts'], queryFn: fetchAccounts })
  const revenueQuery = useQuery({ queryKey: ['crm', 'revenue-impact'], queryFn: fetchRevenueImpact })

  const filtered = useMemo(() => {
    const list = accountsQuery.data?.accounts ?? []
    const q = search.trim().toLowerCase()
    return list.filter((a) => {
      if (lifecycleFilter !== 'all' && a.lifecycle_stage !== lifecycleFilter) return false
      if (!q) return true
      const hay = `${a.name} ${a.domain ?? ''} ${a.owner ?? ''} ${a.relationship_status}`.toLowerCase()
      return hay.includes(q)
    })
  }, [accountsQuery.data?.accounts, lifecycleFilter, search])

  const totals = accountsQuery.data?.totals

  function openAccount(contextId: string) {
    setSelectedId(contextId)
    setDrawerOpen(true)
  }

  function resetCreateForm() {
    setNewName('')
    setNewDomain('')
    setNewLifecycle('prospect')
    setNewOwner('')
    setNewArrDollars('')
    setCreateError(null)
  }

  async function createAccount() {
    if (!newName.trim()) {
      setCreateError('Name is required.')
      return
    }
    setCreating(true)
    setCreateError(null)
    try {
      const arr = newArrDollars.trim() ? Math.round(Number(newArrDollars) * 100) : 0
      const body: Record<string, unknown> = {
        name: newName.trim(),
        lifecycle_stage: newLifecycle,
      }
      if (newDomain.trim()) body.domain = newDomain.trim()
      if (newOwner.trim()) body.owner = newOwner.trim()
      if (arr > 0) body.arr_cents = arr

      const res = await fetch(`${apiBase}/v1/crm/accounts`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const data = (await res.json()) as { account?: AccountSummary; detail?: string }
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)

      await queryClient.invalidateQueries({ queryKey: ['crm', 'accounts'] })
      await queryClient.invalidateQueries({ queryKey: ['crm', 'revenue-impact'] })
      setCreateOpen(false)
      resetCreateForm()
      const id = data.account?.context_id
      if (id) openAccount(id)
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : String(err))
    } finally {
      setCreating(false)
    }
  }

  const loadError = accountsQuery.error
    ? accountsQuery.error instanceof Error
      ? accountsQuery.error.message
      : String(accountsQuery.error)
    : null

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ScrollArea className="h-full">
        <div className="space-y-6 p-6">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div>
              <h1 className="text-lg font-semibold">Accounts & Prospects</h1>
              <p className="text-sm text-muted-foreground">
                Live CRM roll-up from seeded contexts — commercial and operational fields.
              </p>
            </div>
            <Button type="button" onClick={() => setCreateOpen(true)}>
              <PlusIcon className="size-4" />
              New Account
            </Button>
          </div>

          {loadError ? <p className="text-sm text-destructive">{loadError}</p> : null}

          <KpiStrip totals={totals} loading={accountsQuery.isLoading} />

          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <div className="relative flex-1">
              <SearchIcon className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search accounts…"
                className="pl-9"
              />
            </div>
            <div className="flex flex-wrap gap-1">
              {LIFECYCLE_FILTERS.map((stage) => (
                <Button
                  key={stage}
                  type="button"
                  size="sm"
                  variant={lifecycleFilter === stage ? 'secondary' : 'outline'}
                  onClick={() => setLifecycleFilter(stage)}
                >
                  {stage === 'all' ? 'All' : LIFECYCLE_LABEL[stage]}
                </Button>
              ))}
            </div>
          </div>

          <Card>
            <CardHeader className="border-b">
              <CardTitle className="text-base">Accounts</CardTitle>
              <CardDescription>
                {filtered.length} shown
                {accountsQuery.data ? ` · ${accountsQuery.data.accounts.length} total` : ''}
              </CardDescription>
            </CardHeader>
            <CardContent className="p-0">
              {accountsQuery.isLoading ? (
                <p className="p-6 text-sm text-muted-foreground">Loading accounts…</p>
              ) : filtered.length === 0 ? (
                <p className="p-6 text-sm text-muted-foreground">No accounts match this filter.</p>
              ) : (
                <InputTable accounts={filtered} onSelect={openAccount} />
              )}
            </CardContent>
          </Card>

          <RevenueImpactSection
            items={revenueQuery.data?.items ?? []}
            accountNames={
              new Map((accountsQuery.data?.accounts ?? []).map((a) => [a.context_id, a.name]))
            }
            loading={revenueQuery.isLoading}
            error={
              revenueQuery.error
                ? revenueQuery.error instanceof Error
                  ? revenueQuery.error.message
                  : String(revenueQuery.error)
                : null
            }
            onSelectAccount={openAccount}
          />
        </div>
      </ScrollArea>

      <AccountDrawer
        contextId={selectedId}
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        onSaved={() => {
          void queryClient.invalidateQueries({ queryKey: ['crm', 'accounts'] })
          void queryClient.invalidateQueries({ queryKey: ['crm', 'revenue-impact'] })
        }}
      />

      <Dialog
        open={createOpen}
        onOpenChange={(open) => {
          setCreateOpen(open)
          if (!open) resetCreateForm()
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>New account</DialogTitle>
            <DialogDescription>
              Create a standalone account in AIOrg (commercial fields editable until synced from Salesforce).
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            {createError ? <p className="text-sm text-destructive">{createError}</p> : null}
            <div className="space-y-2">
              <Label htmlFor="new-account-name">Name</Label>
              <Input
                id="new-account-name"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="Acme Corp"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-account-domain">Domain</Label>
              <Input
                id="new-account-domain"
                value={newDomain}
                onChange={(e) => setNewDomain(e.target.value)}
                placeholder="acme.com"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-account-lifecycle">Lifecycle stage</Label>
              <select
                id="new-account-lifecycle"
                value={newLifecycle}
                onChange={(e) => setNewLifecycle(e.target.value as LifecycleStage)}
                className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50"
              >
                {(Object.keys(LIFECYCLE_LABEL) as LifecycleStage[]).map((key) => (
                  <option key={key} value={key}>
                    {LIFECYCLE_LABEL[key]}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-account-owner">Owner</Label>
              <Input
                id="new-account-owner"
                value={newOwner}
                onChange={(e) => setNewOwner(e.target.value)}
                placeholder="Taylor"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-account-arr">ARR (USD)</Label>
              <Input
                id="new-account-arr"
                type="number"
                min={0}
                value={newArrDollars}
                onChange={(e) => setNewArrDollars(e.target.value)}
                placeholder="120000"
              />
            </div>
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button type="button" onClick={createAccount} disabled={creating}>
              {creating ? 'Creating…' : 'Create account'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

function KpiStrip({
  totals,
  loading,
}: {
  totals: AccountsListResponse['totals'] | undefined
  loading: boolean
}) {
  const kpis = [
    { label: 'Total ARR', value: totals ? formatUsdCents(totals.total_arr_cents) : '—' },
    { label: 'Open pipeline', value: totals ? formatUsdCents(totals.open_pipeline_cents) : '—' },
    { label: 'Weighted pipeline', value: totals ? formatUsdCents(totals.weighted_pipeline_cents) : '—' },
    { label: 'Accounts', value: totals ? String(totals.account_count) : '—' },
  ]

  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {kpis.map((kpi) => (
        <Card key={kpi.label} className="py-4">
          <CardHeader className="gap-1 px-4 py-0">
            <CardDescription>{kpi.label}</CardDescription>
            <CardTitle className="text-xl tabular-nums">
              {loading ? <span className="text-muted-foreground">…</span> : kpi.value}
            </CardTitle>
          </CardHeader>
        </Card>
      ))}
    </div>
  )
}

function SourceBadge({ source }: { source: CommercialSource }) {
  return (
    <Badge variant={source === 'salesforce' ? 'outline' : 'secondary'}>
      {source === 'salesforce' ? 'Salesforce' : 'AIOrg'}
    </Badge>
  )
}

function InputTable({
  accounts,
  onSelect,
}: {
  accounts: AccountSummary[]
  onSelect: (id: string) => void
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-border bg-muted/40 text-left text-xs text-muted-foreground">
            <th className="px-4 py-3 font-medium">Account</th>
            <th className="px-4 py-3 font-medium">Stage</th>
            <th className="px-4 py-3 font-medium">Relationship</th>
            <th className="px-4 py-3 font-medium text-right">ARR</th>
            <th className="px-4 py-3 font-medium text-right">Open pipeline</th>
            <th className="px-4 py-3 font-medium">Renewal</th>
            <th className="px-4 py-3 font-medium">Source</th>
          </tr>
        </thead>
        <tbody>
          {accounts.map((row) => (
            <tr
              key={row.context_id}
              className="cursor-pointer border-b border-border transition-colors hover:bg-muted/30"
              onClick={() => onSelect(row.context_id)}
            >
              <td className="px-4 py-3">
                <div className="font-medium">{row.name}</div>
                {row.domain ? (
                  <div className="text-xs text-muted-foreground">{row.domain}</div>
                ) : null}
              </td>
              <td className="px-4 py-3">
                <Badge variant="secondary">{LIFECYCLE_LABEL[row.lifecycle_stage]}</Badge>
              </td>
              <td className="px-4 py-3 text-muted-foreground">{row.relationship_status || '—'}</td>
              <td className="px-4 py-3 text-right tabular-nums">{formatUsdCents(row.arr_cents)}</td>
              <td className="px-4 py-3 text-right tabular-nums">
                {formatUsdCents(row.open_pipeline_cents)}
              </td>
              <td className="px-4 py-3 text-muted-foreground">{formatDate(row.renewal_date)}</td>
              <td className="px-4 py-3">
                <SourceBadge source={row.commercial_source} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function RevenueImpactSection({
  items,
  accountNames,
  loading,
  error,
  onSelectAccount,
}: {
  items: RevenueImpactItem[]
  accountNames: Map<string, string>
  loading: boolean
  error: string | null
  onSelectAccount: (id: string) => void
}) {
  return (
    <div className="space-y-3">
      <div>
        <h2 className="text-base font-semibold">Revenue impact by gap / context</h2>
        <p className="text-sm text-muted-foreground">
          Deterministic roll-up from product gaps and linked CRM contexts.
        </p>
      </div>
      {error ? <p className="text-sm text-destructive">{error}</p> : null}
      {loading ? (
        <p className="text-sm text-muted-foreground">Loading revenue impact…</p>
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No linked revenue impact yet.</p>
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {items.map((item) => (
            <Card key={item.source_context_id} className="py-4">
              <CardHeader className="gap-2 px-4 py-0">
                <CardTitle className="text-base leading-snug">{item.source_title}</CardTitle>
                <CardDescription className="font-mono text-xs">{item.source_path}</CardDescription>
              </CardHeader>
              <CardContent className="space-y-3 px-4 pt-4">
                <FormSummaryGrid item={item} />
                {item.account_ids.length > 0 ? (
                  <>
                    <Separator />
                    <AccountIdLinks
                      ids={item.account_ids}
                      accountNames={accountNames}
                      onSelect={onSelectAccount}
                    />
                  </>
                ) : null}
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </div>
  )
}

function FormSummaryGrid({ item }: { item: RevenueImpactItem }) {
  const rows = [
    { label: 'ARR at risk', value: formatUsdCents(item.arr_at_risk_cents) },
    { label: 'Open pipeline', value: formatUsdCents(item.open_pipeline_cents) },
    { label: 'Weighted pipeline', value: formatUsdCents(item.weighted_pipeline_cents) },
    {
      label: 'Linked',
      value: `${item.account_count} accounts · ${item.opportunity_count} opps`,
    },
  ]
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
      {rows.map((row) => (
        <div key={row.label} className="contents">
          <dt className="text-muted-foreground">{row.label}</dt>
          <dd className="text-right font-medium tabular-nums">{row.value}</dd>
        </div>
      ))}
    </dl>
  )
}

function AccountIdLinks({
  ids,
  accountNames,
  onSelect,
}: {
  ids: string[]
  accountNames: Map<string, string>
  onSelect: (id: string) => void
}) {
  return (
    <div className="flex flex-wrap items-center gap-1">
      <span className="mr-1 text-xs text-muted-foreground">Accounts:</span>
      {ids.map((id) => (
        <Button
          key={id}
          type="button"
          variant="ghost"
          size="sm"
          className={cn('h-7 px-2 text-xs')}
          onClick={() => onSelect(id)}
        >
          {accountNames.get(id) ?? `${id.slice(0, 8)}…`}
        </Button>
      ))}
    </div>
  )
}