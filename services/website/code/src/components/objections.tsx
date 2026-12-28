const ITEMS = [
  {
    q: 'Our execs want AI, not a reorg',
    a: 'AIOrg is the AI mandate delivered as one system, not another scattered pilot to defend at the next board meeting. And you don’t have to boil the ocean to get there — it’s designed to supersede your existing processes incrementally, one at a time. But be clear-eyed: those processes will change. If the goal is to say “we did AI” without changing how work gets done, this is the wrong fit.',
  },
  {
    q: 'We’ll just build agents / use a chatbot',
    a: 'You can — spinning up a few agents is a weekend now. The wall comes right after: getting them to share context across sales, product and support, keeping humans in control, tracing every output back to the call it came from, and versioning it all so the system improves instead of drifting. Actual AI Transformation demands that plumbing, and it’s what a DIY chatbot never becomes. We’ve built the plumbing, the reliability, the trust.',
  },
  {
    q: 'Won’t the AI give customers wrong answers?',
    a: 'It answers from your shipped product behavior and current docs, updated as you ship, with humans in the loop. Every answer is grounded in source and traceable back to it.',
  },
  {
    q: 'Can we trust it?',
    a: 'Trust is the foundation of what we offer. Enterprises demand predictability, repeatability and continuous improvement. Agents provide automation, not trust (as we all know). Our system provides the controls, versioning and provenance to make automation trustworthy at enterprise scale. Every output traces back to the call it came from, and every action is logged and reversible. We even have an AI Supervisor that crawls the system looking for problems, flagging them for you and putting you in control of how issues are handled.',
  },
  {
    q: 'What about our people?',
    a: 'You are currently paying intelligent humans. Yet a significant part of their day is spent doing braindead busywork. What would your human ROI be if 100% of their day was spent working on your business rather than in your business? What if sales did 20% more selling and less data entry? What if product did more strategizing and less documenting what they already did? What if CX spent more time fostering relationships and less time in internal meetings?',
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
