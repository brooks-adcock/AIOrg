const ITEMS = [
  {
    q: 'We’ll just build agents / use a chatbot',
    a: 'You’re buying the pipe into product — and the infra to run company-scale ops. DIY usually stops at a chat layer; Claude alone won’t carry enterprise operations.',
  },
  {
    q: 'It’ll feel uncanny',
    a: 'A bit, for now. That cost is still lower than product ignorance and bad CRM data — which this is built to fix.',
  },
  {
    q: 'Can we trust it?',
    a: 'Everything is visible on the graph, logged, and overridable. You stay in command.',
  },
  {
    q: 'What about our people?',
    a: 'Roles change. If the goal is “AI” without changing how work gets done, AIOrg is the wrong fit.',
  },
]

export function Objections() {
  return (
    <section id="objections" className="scroll-mt-20 border-t border-border bg-surface/40">
      <div className="mx-auto max-w-6xl px-6 py-24">
        <div className="max-w-2xl">
          <h2 className="text-3xl sm:text-4xl">Straight answers</h2>
          <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
            The pushback we hear most — and how we answer it.
          </p>
        </div>

        <dl className="mt-14 max-w-3xl space-y-10">
          {ITEMS.map((item) => (
            <div key={item.q} className="border-l-2 border-border-strong pl-5">
              <dt className="font-display text-lg font-medium">{item.q}</dt>
              <dd className="mt-2 leading-relaxed text-muted-foreground">{item.a}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  )
}
