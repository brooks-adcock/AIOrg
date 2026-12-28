import { useEffect, useState } from 'react'
import { useSiteState, type EaRole } from '@/lib/site-state'

const ROLE_OPTIONS: { value: EaRole; label: string }[] = [
  { value: 'sales', label: 'Sales / RevOps' },
  { value: 'product', label: 'Product' },
  { value: 'cx', label: 'CX / Support' },
  { value: 'exec', label: 'Executive (CEO / CPO / CTO / COO)' },
  { value: 'other', label: 'Something else' },
]

type Status = 'idle' | 'submitting' | 'done' | 'error'

export function EarlyAccess() {
  const { requestedRole, requestNonce } = useSiteState()

  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [company, setCompany] = useState('')
  const [role, setRole] = useState<EaRole>('sales')
  const [teamSize, setTeamSize] = useState('')
  const [note, setNote] = useState('')
  const [status, setStatus] = useState<Status>('idle')
  const [error, setError] = useState('')

  // Re-sync the role whenever a door / section CTA requests Early Access.
  useEffect(() => {
    if (requestedRole) setRole(requestedRole)
  }, [requestedRole, requestNonce])

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault()
    if (status === 'submitting') return
    setError('')
    setStatus('submitting')

    try {
      // Same-origin proxy; the API key stays on the website server, never here.
      const res = await fetch('/api/form_request', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ form: 'early_access', name, email, company, role, teamSize, note }),
      })
      if (!res.ok) {
        const data = await res.json().catch(() => ({}))
        const detail =
          typeof data?.detail === 'string' ? data.detail : `Request failed (HTTP ${res.status})`
        throw new Error(detail)
      }
      setStatus('done')
    } catch (err) {
      setStatus('error')
      setError(err instanceof Error ? err.message : 'Something went wrong. Try again shortly.')
    }
  }

  return (
    <section id="early-access" className="scroll-mt-20 border-t border-border">
      <div className="mx-auto grid max-w-6xl gap-12 px-6 py-24 lg:grid-cols-2 lg:gap-20">
        <div>
          <span className="inline-flex items-center gap-2 rounded-full border border-border-strong bg-surface/70 px-3 py-1 text-sm text-muted-foreground">
            Early Access
          </span>
          <h2 className="mt-5 text-3xl sm:text-4xl">Request Early Access</h2>
          <p className="mt-4 max-w-md text-lg leading-relaxed text-muted-foreground">
            Early Access is invite-managed while we onboard the first software companies.
            Tell us where you&rsquo;re coming in, and we&rsquo;ll reach out.
          </p>
          <p className="mt-4 max-w-md leading-relaxed text-muted-foreground">
            One detail worth noticing: this form doesn&rsquo;t drop into a spreadsheet. Your
            request is logged straight into AIOrg&rsquo;s own running organization as an inbound
            conversation — so you&rsquo;re already watching the product work.
          </p>
        </div>

        <div className="rounded-xl border border-border bg-surface-raised p-6 sm:p-8">
          {status === 'done' ? (
            <div className="flex h-full flex-col justify-center">
              <h3 className="text-2xl">Request received.</h3>
              <p className="mt-3 leading-relaxed text-muted-foreground">
                It just landed in our org graph as a new conversation. We&rsquo;ll be in touch at{' '}
                <span className="text-foreground">{email}</span>.
              </p>
            </div>
          ) : (
            <form onSubmit={onSubmit} className="grid gap-5">
              <Field label="Name">
                <input
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  autoComplete="name"
                  className="ea-input"
                />
              </Field>
              <Field label="Work email">
                <input
                  required
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  autoComplete="email"
                  className="ea-input"
                />
              </Field>
              <Field label="Company">
                <input
                  required
                  value={company}
                  onChange={(e) => setCompany(e.target.value)}
                  autoComplete="organization"
                  className="ea-input"
                />
              </Field>
              <div className="grid gap-5 sm:grid-cols-2">
                <Field label="Coming in as">
                  <select
                    value={role}
                    onChange={(e) => setRole(e.target.value as EaRole)}
                    className="ea-input"
                  >
                    {ROLE_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>
                        {o.label}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="Team size (optional)">
                  <select
                    value={teamSize}
                    onChange={(e) => setTeamSize(e.target.value)}
                    className="ea-input"
                  >
                    <option value="">—</option>
                    <option value="1–25">1–25</option>
                    <option value="26–100">26–100</option>
                    <option value="101–500">101–500</option>
                    <option value="500+">500+</option>
                  </select>
                </Field>
              </div>
              <Field label="Anything specific? (optional)">
                <textarea
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  rows={3}
                  className="ea-input resize-none"
                />
              </Field>

              {status === 'error' && (
                <p className="text-sm" style={{ color: 'var(--node-agent-specialist)' }}>
                  {error}
                </p>
              )}

              <button
                type="submit"
                disabled={status === 'submitting'}
                className="mt-1 rounded-lg bg-brand px-5 py-2.5 font-medium text-brand-foreground transition-opacity hover:opacity-90 disabled:opacity-60"
              >
                {status === 'submitting' ? 'Sending…' : 'Request Early Access'}
              </button>
            </form>
          )}
        </div>
      </div>
    </section>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="grid gap-1.5">
      <span className="text-sm text-muted-foreground">{label}</span>
      {children}
    </label>
  )
}
