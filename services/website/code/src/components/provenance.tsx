const CAPABILITIES = [
  {
    term: 'Rewind',
    def: 'See your company exactly as it stood — what it knew and believed — on any past day.',
  },
  {
    term: 'Trace it to the source',
    def: 'Follow any plan back through every step to the call it came from, and the sentence that caused it.',
  },
  {
    term: 'Run it again',
    def: 'Re-run any virtual employee from a past moment to see what it would do differently now.',
  },
]

const TRAIL = [
  { label: 'Acme prospect call', meta: 'Mar 3', color: 'var(--node-document)' },
  { label: 'Product gaps', meta: 'v9', color: 'var(--node-collection)' },
  { label: 'Billing PRD', meta: 'v4', color: 'var(--node-document)' },
]

export function Provenance() {
  return (
    <section id="history" className="mx-auto max-w-6xl scroll-mt-20 px-6 py-24">
      <div className="grid gap-14 lg:grid-cols-2 lg:gap-20">
        <div>
          <h2 className="text-3xl sm:text-4xl">You can only command what you can see</h2>
          <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
            Handing work to AI is only safe if you can question it. With AIOrg, every
            decision answers for itself — what it was based on, who changed it, and why.
            Follow any plan back to the customer who asked for it. Look at your company
            as it stood last quarter. Send a piece of work back to be done again. Nothing
            it learns is lost, and nothing it decides is a mystery.
          </p>

          <dl className="mt-10 space-y-6">
            {CAPABILITIES.map((c) => (
              <div key={c.term} className="border-l-2 border-border-strong pl-5">
                <dt className="font-display text-base font-medium">{c.term}</dt>
                <dd className="mt-1 max-w-md leading-relaxed text-muted-foreground">
                  {c.def}
                </dd>
              </div>
            ))}
          </dl>
        </div>

        {/* A lineage trail: one plan, traced back to the call behind it. */}
        <div className="flex flex-col justify-center">
          <div className="rounded-xl border border-border bg-surface/50 p-7">
            <p className="text-sm text-muted-foreground">Where did this requirement come from?</p>
            <div className="mt-6 flex flex-col gap-3">
              {TRAIL.map((t, i) => (
                <div key={t.label} className="flex items-center gap-4">
                  <span className="relative flex w-3 justify-center">
                    <span
                      className="h-3 w-3 rounded-full"
                      style={{ backgroundColor: t.color }}
                    />
                    {i < TRAIL.length - 1 && (
                      <span
                        className="absolute top-3 h-[calc(100%+0.75rem)] w-px"
                        style={{ background: 'var(--border-strong)' }}
                        aria-hidden
                      />
                    )}
                  </span>
                  <span className="flex items-baseline gap-2">
                    <span className="font-display text-base">{t.label}</span>
                    <span className="font-display text-sm text-muted-foreground">{t.meta}</span>
                  </span>
                </div>
              ))}
            </div>
            <blockquote className="mt-7 border-t border-border pt-5 text-lg italic leading-relaxed">
              “We’d have signed if pricing weren’t per-seat.”
              <span className="mt-2 block text-sm not-italic leading-relaxed text-muted-foreground">
                Said by the customer at 03:42 on the Acme call. This is the sentence the
                pricing plan was built on.
              </span>
            </blockquote>
          </div>
        </div>
      </div>
    </section>
  )
}
