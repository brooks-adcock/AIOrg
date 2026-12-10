const PAINS = [
  {
    title: 'Siloed AI that never adds up',
    body: 'A bot for sales, a tool for support, a pilot in engineering — none of them become a company that actually runs differently.',
  },
  {
    title: 'SDR/BDR burns cash at the top of the funnel',
    body: 'High labor, low early hit rate, lower-skilled work that is hard to A/B and easy to staff with inconsistent product knowledge and messy CRM entry.',
  },
  {
    title: 'Loud feedback beats revenue risk',
    body: 'Product hears whoever yelled last. The calls that should set the roadmap stay trapped in notes, Gong clips, and tribal memory.',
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
            The companies we talk to already bought tools and spun up agents. The
            work still doesn’t compound — and the expensive early funnel is still
            human.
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
