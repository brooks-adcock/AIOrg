const ITEMS = [
  {
    q: 'Our execs want AI, not a reorg',
    a: 'We replace your old processes one at a time, so change comes at your pace. If the goal is to announce you “did AI” without changing how work actually gets done, we’re the wrong fit.',
  },
  {
    q: 'We’ll just build agents / use a chatbot',
    a: 'Agents are the easy part. The hard part is the system around them: shared context across teams, humans in command, and a traceable record of every decision. That’s what we built, and what a chatbot never becomes.',
  },
  {
    q: 'Won’t the AI give customers wrong answers?',
    a: 'You control exactly what your agents say and how they say it. They answer only from your current product docs, updated every time you ship, and every answer traces back to a real source.',
  },
  {
    q: 'Can we trust it?',
    a: 'Agents give you automation; we add the trust. Every output traces to its source, every change is versioned, and an AI Supervisor flags problems for you to resolve.',
  },
  {
    q: 'What about our people?',
    a: 'You hire brilliant people, then bury them in busywork. Hand that time back and sales sells, product strategizes, and CX builds relationships: your team finally works on the business, not in it.',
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
