import { useSiteState } from '@/lib/site-state'

const WINS = [
  {
    title: 'A/B the role, not the headcount',
    body: 'Run SPICED against BANT (or your own playbook), measure which variant books and qualifies, and ship the winner — without hiring another pod.',
  },
  {
    title: 'Perfect product knowledge, every call',
    body: 'The virtual SDR works from the same enablement context every time — pricing, ICP, objections — instead of whatever the last standup happened to cover.',
  },
  {
    title: 'CRM hygiene with no rep data entry',
    body: 'Qualification and notes land in the system the way a prospect call should: structured, complete, and usable downstream. Compliance stops being a nag and becomes a byproduct.',
  },
]

export function LandSdr() {
  const { openSdr, openEarlyAccess } = useSiteState()

  return (
    <section id="sales" className="mx-auto max-w-6xl scroll-mt-20 px-6 py-24">
      <div className="max-w-2xl">
        <span
          className="inline-flex items-center gap-2 text-sm font-medium"
          style={{ color: 'var(--node-agent-specialist)' }}
        >
          <span
            className="h-2 w-2 rounded-full"
            style={{ backgroundColor: 'var(--node-agent-specialist)' }}
          />
          Sales / RevOps
        </span>
        <h2 className="mt-4 text-3xl sm:text-4xl">CRM compliance that finally sticks</h2>
        <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
          RevOps and sales leaders feel the top-of-funnel cost first. AIOrg runs the
          high-cost, low-yield front of the funnel as a virtual employee you can watch,
          A/B, and overrule — and every conversation lands structured, complete, and
          downstream-ready.
        </p>
      </div>

      <ul className="mt-14 space-y-10">
        {WINS.map((w, i) => (
          <li key={w.title} className="relative flex gap-6">
            <span
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full font-display text-sm font-semibold"
              style={{
                color: 'var(--node-agent-specialist)',
                background: 'var(--background)',
                boxShadow: 'inset 0 0 0 1.5px var(--node-agent-specialist)',
              }}
            >
              {i + 1}
            </span>
            <div className="pt-1.5">
              <h3 className="text-xl">{w.title}</h3>
              <p className="mt-2 max-w-xl leading-relaxed text-muted-foreground">{w.body}</p>
            </div>
          </li>
        ))}
      </ul>

      <div className="mt-14 rounded-xl border border-border bg-surface/50 p-7 sm:flex sm:items-center sm:justify-between sm:gap-8">
        <div className="max-w-md">
          <p className="font-display text-lg">
            This isn&rsquo;t a mockup. The inbound SDR runs on this very site.
          </p>
          <p className="mt-2 leading-relaxed text-muted-foreground">
            Jump on a live video call and watch it qualify you from our own enablement
            playbook — then log the conversation into the graph like a real prospect call.
          </p>
        </div>
        <div className="mt-5 flex shrink-0 flex-wrap gap-3 sm:mt-0">
          <button
            type="button"
            onClick={openSdr}
            className="inline-flex items-center gap-2 rounded-lg bg-brand px-5 py-2.5 font-medium text-brand-foreground transition-opacity hover:opacity-90"
          >
            <span className="relative flex h-2 w-2">
              <span className="node-glow absolute inline-flex h-full w-full rounded-full bg-node-agent-specialist" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-node-agent-specialist" />
            </span>
            Talk to the AI SDR
          </button>
          <button
            type="button"
            onClick={() => openEarlyAccess('sales')}
            className="rounded-lg border border-border-strong px-5 py-2.5 font-medium text-foreground transition-colors hover:bg-surface"
          >
            Request access
          </button>
        </div>
      </div>
    </section>
  )
}
