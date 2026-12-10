import { useEffect, useState, type ReactNode } from 'react'
import { CloudIcon } from 'lucide-react'

import {
  formatUsdCents,
  type AccountSummary,
  type CommercialSource,
  type LifecycleStage,
} from '@/components/crm/accounts-view'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { Textarea } from '@/components/ui/textarea'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

const LIFECYCLE_LABEL: Record<LifecycleStage, string> = {
  prospect: 'Prospect',
  customer: 'Customer',
  churned: 'Churned',
  disqualified: 'Disqualified',
}

type CrmOpportunity = {
  context_id: string
  account_context_id: string
  name: string
  stage: string
  amount_cents: number
  probability_pct: number
  close_date: string | null
  is_closed: boolean
  is_won: boolean
  owner: string | null
  commercial_source: CommercialSource
  qualification_framework: string | null
  qualification_summary: string
  next_step: string
  blockers: string
  narrative: string
  updated_at: string
}

type CrmContact = {
  context_id: string
  account_context_id: string
  full_name: string
  email: string | null
  title: string | null
  phone: string | null
  role: string
  sentiment: string
  commercial_source: CommercialSource
  updated_at: string
}

type ContextVersion = {
  id: string
  version_num: number
  actor_type: string
  actor_id: string
  change_summary: string
  created_at: string
}

type RevenueLink = {
  id: string
  source_context_id: string
  source_title: string
  source_path: string
  link_kind: string
  note: string
  created_at: string
}

type AccountDetail = {
  account: AccountSummary & { narrative: string }
  opportunities: CrmOpportunity[]
  contacts: CrmContact[]
  versions: ContextVersion[]
  revenue_links: RevenueLink[]
}

type AccountDrawerProps = {
  contextId: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
  onSaved?: () => void
}

type CommercialForm = {
  name: string
  domain: string
  lifecycle_stage: LifecycleStage
  owner: string
  arrDollars: string
  renewal_date: string
}

type OperationalForm = {
  relationship_status: string
  health_score: string
  next_step: string
  summary: string
}

function emptyCommercial(): CommercialForm {
  return {
    name: '',
    domain: '',
    lifecycle_stage: 'prospect',
    owner: '',
    arrDollars: '',
    renewal_date: '',
  }
}

function emptyOperational(): OperationalForm {
  return {
    relationship_status: '',
    health_score: '',
    next_step: '',
    summary: '',
  }
}

function formatDateTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function formatDate(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

function isoDateInputValue(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10)
  return d.toISOString().slice(0, 10)
}

function detailToForms(detail: AccountDetail): {
  commercial: CommercialForm
  operational: OperationalForm
  narrative: string
} {
  const { account } = detail
  return {
    commercial: {
      name: account.name,
      domain: account.domain ?? '',
      lifecycle_stage: account.lifecycle_stage,
      owner: account.owner ?? '',
      arrDollars: account.arr_cents ? String(account.arr_cents / 100) : '',
      renewal_date: isoDateInputValue(account.renewal_date),
    },
    operational: {
      relationship_status: account.relationship_status,
      health_score:
        account.health_score === null || account.health_score === undefined
          ? ''
          : String(account.health_score),
      next_step: account.next_step,
      summary: account.summary,
    },
    narrative: account.narrative,
  }
}

export function AccountDrawer({ contextId, open, onOpenChange, onSaved }: AccountDrawerProps) {
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [detail, setDetail] = useState<AccountDetail | null>(null)
  const [commercial, setCommercial] = useState<CommercialForm>(emptyCommercial)
  const [operational, setOperational] = useState<OperationalForm>(emptyOperational)
  const [narrative, setNarrative] = useState('')
  const [changeSummary, setChangeSummary] = useState('')

  useEffect(() => {
    if (!open || !contextId) {
      setDetail(null)
      setError(null)
      return
    }
    let cancelled = false
    ;(async () => {
      setLoading(true)
      setError(null)
      try {
        const res = await fetch(`${apiBase}/v1/crm/accounts/${contextId}`)
        const data = (await res.json()) as AccountDetail & { detail?: string }
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
        if (cancelled) return
        setDetail(data)
        const forms = detailToForms(data)
        setCommercial(forms.commercial)
        setOperational(forms.operational)
        setNarrative(forms.narrative)
        setChangeSummary('')
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err))
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [open, contextId])

  const salesforceLocked = detail?.account.commercial_source === 'salesforce'

  async function save() {
    if (!contextId || !detail) return
    setSaving(true)
    setError(null)
    try {
      const operationalBody = {
        relationship_status: operational.relationship_status,
        health_score: operational.health_score.trim()
          ? Number(operational.health_score)
          : null,
        next_step: operational.next_step,
        summary: operational.summary,
      }

      const body: Record<string, unknown> = {
        operational: operationalBody,
        narrative,
      }
      if (changeSummary.trim()) body.change_summary = changeSummary.trim()

      if (!salesforceLocked) {
        const arr = commercial.arrDollars.trim()
          ? Math.round(Number(commercial.arrDollars) * 100)
          : 0
        body.commercial = {
          name: commercial.name.trim(),
          domain: commercial.domain.trim() || null,
          lifecycle_stage: commercial.lifecycle_stage,
          owner: commercial.owner.trim() || null,
          arr_cents: arr,
          renewal_date: commercial.renewal_date.trim() || null,
        }
      }

      const res = await fetch(`${apiBase}/v1/crm/accounts/${contextId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const data = (await res.json()) as AccountDetail & { detail?: string }
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      setDetail(data)
      const forms = detailToForms(data)
      setCommercial(forms.commercial)
      setOperational(forms.operational)
      setNarrative(forms.narrative)
      setChangeSummary('')
      onSaved?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="flex w-full flex-col gap-0 overflow-hidden p-0 sm:max-w-xl">
        <SheetHeader className="border-b border-border px-6 py-4">
          <SheetTitle>{detail?.account.name ?? 'Account'}</SheetTitle>
          <SheetDescription>
            {detail?.account.path ?? 'Commercial and operational CRM projection'}
          </SheetDescription>
        </SheetHeader>

        <ScrollArea className="min-h-0 flex-1">
          <div className="space-y-6 px-6 py-4">
            {loading ? <p className="text-sm text-muted-foreground">Loading account…</p> : null}
            {error ? <p className="text-sm text-destructive">{error}</p> : null}

            {detail ? (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="secondary">{LIFECYCLE_LABEL[detail.account.lifecycle_stage]}</Badge>
                  <Badge variant={salesforceLocked ? 'outline' : 'secondary'}>
                    {detail.account.commercial_source === 'salesforce' ? 'Salesforce' : 'AIOrg'}
                  </Badge>
                  {salesforceLocked ? (
                    <span className="flex items-center gap-1 text-xs text-muted-foreground">
                      <CloudIcon className="size-3.5" />
                      Salesforce-managed commercial fields
                    </span>
                  ) : null}
                </div>

                <section className="space-y-4">
                  <h3 className="text-sm font-semibold">Commercial</h3>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label="Name">
                      <Input
                        value={commercial.name}
                        disabled={salesforceLocked}
                        onChange={(e) => setCommercial((c) => ({ ...c, name: e.target.value }))}
                      />
                    </Field>
                    <Field label="Domain">
                      <Input
                        value={commercial.domain}
                        disabled={salesforceLocked}
                        onChange={(e) => setCommercial((c) => ({ ...c, domain: e.target.value }))}
                      />
                    </Field>
                    <Field label="Lifecycle">
                      <select
                        disabled={salesforceLocked}
                        value={commercial.lifecycle_stage}
                        onChange={(e) =>
                          setCommercial((c) => ({
                            ...c,
                            lifecycle_stage: e.target.value as LifecycleStage,
                          }))
                        }
                        className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        {(Object.keys(LIFECYCLE_LABEL) as LifecycleStage[]).map((key) => (
                          <option key={key} value={key}>
                            {LIFECYCLE_LABEL[key]}
                          </option>
                        ))}
                      </select>
                    </Field>
                    <Field label="Owner">
                      <Input
                        value={commercial.owner}
                        disabled={salesforceLocked}
                        onChange={(e) => setCommercial((c) => ({ ...c, owner: e.target.value }))}
                      />
                    </Field>
                    <Field label="ARR (USD)">
                      <Input
                        type="number"
                        min={0}
                        value={commercial.arrDollars}
                        disabled={salesforceLocked}
                        onChange={(e) =>
                          setCommercial((c) => ({ ...c, arrDollars: e.target.value }))
                        }
                      />
                    </Field>
                    <Field label="Renewal date">
                      <Input
                        type="date"
                        value={commercial.renewal_date}
                        disabled={salesforceLocked}
                        onChange={(e) =>
                          setCommercial((c) => ({ ...c, renewal_date: e.target.value }))
                        }
                      />
                    </Field>
                  </div>
                </section>

                <Separator />

                <section className="space-y-4">
                  <h3 className="text-sm font-semibold">Operational</h3>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label="Relationship status">
                      <Input
                        value={operational.relationship_status}
                        onChange={(e) =>
                          setOperational((o) => ({ ...o, relationship_status: e.target.value }))
                        }
                      />
                    </Field>
                    <Field label="Health score">
                      <Input
                        type="number"
                        min={0}
                        max={100}
                        value={operational.health_score}
                        onChange={(e) =>
                          setOperational((o) => ({ ...o, health_score: e.target.value }))
                        }
                      />
                    </Field>
                  </div>
                  <Field label="Next step">
                    <Input
                      value={operational.next_step}
                      onChange={(e) => setOperational((o) => ({ ...o, next_step: e.target.value }))}
                    />
                  </Field>
                  <Field label="Summary">
                    <Textarea
                      value={operational.summary}
                      onChange={(e) => setOperational((o) => ({ ...o, summary: e.target.value }))}
                      className="min-h-20"
                    />
                  </Field>
                </section>

                <Separator />

                <Field label="Narrative">
                  <Textarea
                    value={narrative}
                    onChange={(e) => setNarrative(e.target.value)}
                    className="min-h-24"
                  />
                </Field>

                <Field label="Change summary (optional)">
                  <Input
                    value={changeSummary}
                    onChange={(e) => setChangeSummary(e.target.value)}
                    placeholder="What changed in this save"
                  />
                </Field>

                <Button type="button" onClick={save} disabled={saving}>
                  {saving ? 'Saving…' : 'Save changes'}
                </Button>

                <Separator />

                <ListSection title={`Opportunities (${detail.opportunities.length})`}>
                  {detail.opportunities.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No linked opportunities.</p>
                  ) : (
                    <ul className="space-y-3">
                      {detail.opportunities.map((opp) => (
                        <li
                          key={opp.context_id}
                          className="rounded-lg border border-border bg-muted/20 p-3 text-sm"
                        >
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <span className="font-medium">{opp.name}</span>
                            <Badge variant="outline">{opp.stage}</Badge>
                          </div>
                          <p className="mt-1 text-xs text-muted-foreground">
                            {formatUsdCents(opp.amount_cents)} · {opp.probability_pct}% · close{' '}
                            {formatDate(opp.close_date)}
                          </p>
                          {opp.next_step ? (
                            <p className="mt-2 text-xs">Next: {opp.next_step}</p>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  )}
                </ListSection>

                <ListSection title={`Contacts (${detail.contacts.length})`}>
                  {detail.contacts.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No contacts on file.</p>
                  ) : (
                    <ul className="space-y-3">
                      {detail.contacts.map((contact) => (
                        <li
                          key={contact.context_id}
                          className="rounded-lg border border-border bg-muted/20 p-3 text-sm"
                        >
                          <div className="font-medium">{contact.full_name}</div>
                          <p className="text-xs text-muted-foreground">
                            {[contact.title, contact.email].filter(Boolean).join(' · ') || '—'}
                          </p>
                          <p className="mt-1 text-xs">
                            {contact.role}
                            {contact.sentiment ? ` · ${contact.sentiment}` : ''}
                          </p>
                        </li>
                      ))}
                    </ul>
                  )}
                </ListSection>

                <ListSection title={`Linked gaps / signals (${detail.revenue_links.length})`}>
                  {detail.revenue_links.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No revenue links.</p>
                  ) : (
                    <ul className="space-y-3">
                      {detail.revenue_links.map((link) => (
                        <li
                          key={link.id}
                          className="rounded-lg border border-border bg-muted/20 p-3 text-sm"
                        >
                          <div className="font-medium">{link.source_title}</div>
                          <p className="font-mono text-xs text-muted-foreground">{link.source_path}</p>
                          <p className="mt-1 text-xs">
                            {link.link_kind}
                            {link.note ? ` · ${link.note}` : ''}
                          </p>
                        </li>
                      ))}
                    </ul>
                  )}
                </ListSection>

                <ListSection title={`Version history (${detail.versions.length})`}>
                  {detail.versions.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No versions recorded.</p>
                  ) : (
                    <ul className="space-y-3">
                      {detail.versions.map((ver) => (
                        <li
                          key={ver.id}
                          className="rounded-lg border border-border p-3 text-sm"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                            <span>
                              v{ver.version_num} · {ver.actor_type}/{ver.actor_id}
                            </span>
                            <span>{formatDateTime(ver.created_at)}</span>
                          </div>
                          <p className="mt-2">{ver.change_summary || '—'}</p>
                        </li>
                      ))}
                    </ul>
                  )}
                </ListSection>

                <p className="pb-4 text-xs text-muted-foreground">
                  Updated {formatDateTime(detail.account.updated_at)} · ARR{' '}
                  {formatUsdCents(detail.account.arr_cents)} · Open pipeline{' '}
                  {formatUsdCents(detail.account.open_pipeline_cents)}
                </p>
              </>
            ) : null}
          </div>
        </ScrollArea>
      </SheetContent>
    </Sheet>
  )
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="space-y-2">
      <Label>{label}</Label>
      {children}
    </div>
  )
}

function ListSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-3">
      <h3 className="text-sm font-semibold">{title}</h3>
      {children}
    </section>
  )
}