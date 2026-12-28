const PAINS = [
  {
    title: 'Siloed AI that never compounds',
    body: 'A bot for sales, a tool for support, a pilot in engineering. None of them become an organization that actually operates differently — they just add tools to explain at the next board review.',
  },
  {
    title: 'The expensive work is still manual',
    body: 'Top-of-funnel SDR labor, CRM hygiene, ticket triage, doc upkeep — high-cost, low-yield work that is easy to staff badly, hard to improve, and never quite done.',
  },
  {
    title: 'The roadmap runs on whoever yelled last',
    body: 'The calls that should set priorities stay trapped in Gong clips, notes, and tribal memory. Revenue risk loses to volume, and product hears the loudest voice instead of the costliest problem.',
  },
]

export function Problem() {
  return (
    <section id="problem" className="scroll-mt-20 border-t border-border bg-surface/40">
      <div className="mx-auto max-w-6xl px-6 py-24">
        <div className="max-w-2xl">
          <h2 className="text-3xl sm:text-4xl">
            You wanted an AI transformation. You got a pile of pilots.
          </h2>
          <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
            Executives are told to &ldquo;do AI.&rdquo; The mandate gets hand-waved to an
            expert or scattered across teams, and the work never adds up to a company that
            runs differently. Meanwhile the expensive, manual work stays exactly where it was.
          </p>
        </div>

        <ul className="mt-14 grid gap-10 md:grid-cols-3">
          {PAINS.map((p) => (
            <li key={p.title}>
              <h3 className="font-display text-xl">{p.title}</h3>
              <p className="mt-3 leading-relaxed text-muted-foreground">{p.body}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  )
}
