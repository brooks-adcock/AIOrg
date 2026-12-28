const ITEMS = [
  {
    q: 'Our execs want AI, not a reorg',
    a: 'AIOrg is the AI mandate delivered as one system across the org — not another scattered pilot to defend at the next board meeting. If the goal is to say “we did AI” without changing how work gets done, this is the wrong fit.',
  },
  {
    q: 'We’ll just build agents / use a chatbot',
    a: 'You’re buying the pipe between functions — and the infrastructure to run company-scale ops. DIY usually stops at a chat layer; a raw model alone won’t carry enterprise operations end to end.',
  },
  {
    q: 'Won’t the AI give customers wrong answers?',
    a: 'It answers from your shipped product behavior and current docs, updated as you ship, with humans in the loop. Every answer is grounded in source and traceable back to it.',
  },
  {
    q: 'Can we trust it?',
    a: 'Everything is visible on the graph, logged, and overridable. The supervisor flags its own concerns for you. You hold final authority over every decision.',
  },
  {
    q: 'What about our people?',
    a: 'Roles change — the quotidian work leaves, the judgment stays human. AIOrg is built to enable people to the maximum, not to quietly replace the hard parts.',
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
