import { useSiteState } from '@/lib/site-state'

const BLOCKS = [
  {
    title: 'Answers on demand — never wait on product',
    body: 'Product documentation that updates itself as the product ships. When a pull request merges, the docs, release notes, and support answers move with it. CX just asks and gets a current, source-grounded answer — no ticket to product, no doc that is three releases stale.',
  },
  {
    title: 'Collaboration with no added overhead',
    body: 'Customer calls, tickets, and escalations extract into shared context automatically and flow to the team that owns them. Interdepartmental collaboration happens as a byproduct of the work — not as another standing meeting or a Slack thread that dies.',
  },
]

export function Cx() {
  const { openEarlyAccess } = useSiteState()

  return (
    <section id="cx" className="mx-auto max-w-6xl scroll-mt-20 px-6 py-24">
      <div className="max-w-2xl">
        <span
          className="inline-flex items-center gap-2 text-sm font-medium"
          style={{ color: 'var(--node-document)' }}
        >
          <span
            className="h-2 w-2 rounded-full"
            style={{ backgroundColor: 'var(--node-document)' }}
          />
          CX / Support
        </span>
        <h2 className="mt-4 text-3xl sm:text-4xl">The product knowledge is always current. Just ask it.</h2>
        <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
          Support teams lose hours to stale documentation and cross-team handoffs. AIOrg
          removes both: the AI knows the whole product, stays current in real time, and keeps
          the work moving between teams on its own.
        </p>
      </div>

      <div className="mt-14 grid gap-6 md:grid-cols-2">
        {BLOCKS.map((b) => (
          <div key={b.title} className="rounded-xl border border-border bg-surface/50 p-7">
            <h3 className="font-display text-xl">{b.title}</h3>
            <p className="mt-3 leading-relaxed text-muted-foreground">{b.body}</p>
          </div>
        ))}
      </div>

      <div className="mt-10">
        <button
          type="button"
          onClick={() => openEarlyAccess('cx')}
          className="inline-flex rounded-lg bg-brand px-5 py-2.5 font-medium text-brand-foreground transition-opacity hover:opacity-90"
        >
          Request access for CX
        </button>
      </div>
    </section>
  )
}
