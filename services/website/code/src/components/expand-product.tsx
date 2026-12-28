const TRAIL = [
  { label: 'Prospect call', meta: 'today', color: 'var(--node-document)' },
  { label: 'Structured gaps & bugs', meta: 'by account', color: 'var(--node-collection)' },
  { label: 'Revenue-ranked PRD', meta: 'impact clear', color: 'var(--node-document)' },
]

export function ExpandProduct() {
  return (
    <section id="product" className="scroll-mt-20 border-y border-border bg-surface/40">
      <div className="mx-auto grid max-w-6xl gap-14 px-6 py-24 lg:grid-cols-2 lg:gap-20">
        <div>
          <span
            className="inline-flex items-center gap-2 text-sm font-medium"
            style={{ color: 'var(--node-collection)' }}
          >
            <span
              className="h-2 w-2 rounded-full"
              style={{ backgroundColor: 'var(--node-collection)' }}
            />
            Product
          </span>
          <h2 className="mt-4 text-3xl sm:text-4xl">Gaps and bugs, ranked by revenue</h2>
          <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
            This is where DIY agents and chatbots fall short. Every conversation becomes
            structured gap-and-bug data, tied to accounts, with revenue attached — so product
            can separate loud from revenue-risk and prioritize PRDs with a clear sense of impact.
          </p>
          <p className="mt-4 max-w-md leading-relaxed text-muted-foreground">
            And nothing is a black box: any PRD traces back through the distillations to the
            exact calls that justified it. Your PM sees the evidence, not just the output.
          </p>
        </div>

        <div className="flex flex-col justify-center">
          <div className="rounded-xl border border-border bg-surface-raised p-7">
            <p className="text-sm text-muted-foreground">From call to roadmap</p>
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
                  <span className="flex flex-wrap items-baseline gap-2">
                    <span className="font-display text-base">{t.label}</span>
                    <span className="font-display text-sm text-muted-foreground">{t.meta}</span>
                  </span>
                </div>
              ))}
            </div>
            <p className="mt-7 border-t border-border pt-5 leading-relaxed text-muted-foreground">
              The same call that qualified the prospect also updates what product should
              build next — with the account and revenue still attached, and the source call
              one click away.
            </p>
          </div>
        </div>
      </div>
    </section>
  )
}
