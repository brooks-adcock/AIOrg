import { useSiteState, type EaRole } from '@/lib/site-state'

const DOORS: {
  role: EaRole
  tag: string
  color: string
  title: string
  body: string
  anchor: string
}[] = [
  {
    role: 'sales',
    tag: 'Sales / RevOps',
    color: 'var(--node-agent-specialist)',
    title: 'CRM compliance that finally sticks',
    body: 'Every prospect call qualified, noted, and logged — structured the way RevOps wishes reps did it, with zero data entry. The rep just talks.',
    anchor: '#sales',
  },
  {
    role: 'product',
    tag: 'Product',
    color: 'var(--node-collection)',
    title: 'Gaps and bugs, straight from the source conversation, faithfully tied to revenue opportunity and risk',
    body: 'Every issue tied to an account and ranked by revenue at risk — not by who complained loudest. PRDs arrive with impact already attached.',
    anchor: '#product',
  },
  {
    role: 'cx',
    tag: 'CX / Support',
    color: 'var(--node-document)',
    title: 'Never wait on product for docs again',
    body: 'The AI knows the whole product and stays current in real time — your team just asks. Calls, tickets, and escalations route themselves. No added overhead.',
    anchor: '#cx',
  },
]

export function EntryDoors() {
  const { openEarlyAccess } = useSiteState()

  return (
    <section id="doors" className="scroll-mt-20 border-t border-border">
      <div className="mx-auto max-w-6xl px-6 py-24">
        <div>
          <h2 className="text-3xl sm:text-4xl">Real AI Transformation can start where you need it most</h2>
          <p className="mt-4 max-w-2xl text-lg leading-relaxed text-muted-foreground">
            Teams land AIOrg from wherever the pain is loudest. However you come in, you
            arrive in the same AI organization — and it compounds from there.
          </p>
        </div>

        <div className="mt-14 grid gap-6 md:grid-cols-3">
          {DOORS.map((d) => (
            <div
              key={d.role}
              className="group flex flex-col rounded-xl border border-border bg-surface/50 p-7 transition-colors hover:border-border-strong"
            >
              <span
                className="inline-flex w-fit items-center gap-2 text-sm font-medium"
                style={{ color: d.color }}
              >
                <span className="h-2 w-2 rounded-full" style={{ backgroundColor: d.color }} />
                {d.tag}
              </span>
              <h3 className="mt-4 font-display text-xl">{d.title}</h3>
              <p className="mt-3 flex-1 leading-relaxed text-muted-foreground">{d.body}</p>
              <div className="mt-6 flex items-center gap-4">
                <a
                  href={d.anchor}
                  className="text-sm font-medium text-foreground underline-offset-4 hover:underline"
                >
                  See how &rarr;
                </a>
                <button
                  type="button"
                  onClick={() => openEarlyAccess(d.role)}
                  className="text-sm text-muted-foreground transition-colors hover:text-foreground"
                >
                  Request access
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}
