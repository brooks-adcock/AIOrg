import { KIND_COLOR, KIND_LABEL, LEGEND } from '@/lib/graph'
import { OrgGraph } from '@/components/org-graph'

const STEPS = [
  {
    color: 'var(--node-connector)',
    title: 'Work enters once',
    body: 'Prospect calls, customer calls, and the tools you already use feed the graph — Gong, Meet, Salesforce, Jira.',
  },
  {
    color: 'var(--node-agent-llm)',
    title: 'Virtual employees distill it',
    body: 'Each role reads upstream context and writes the next: research, plans, stories. Nothing is re-learned from scratch.',
  },
  {
    color: 'var(--node-agent-specialist)',
    title: 'You stay in command',
    body: 'Watch any decision, redirect it, or roll it back. Finished work can land in the tools your teams already use.',
  },
]

export function HowItHolds() {
  return (
    <section id="how" className="mx-auto max-w-6xl scroll-mt-20 px-6 py-24">
      <div className="max-w-2xl">
        <h2 className="text-3xl sm:text-4xl">One company graph — so the work compounds</h2>
        <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
          Sales, product, and CX aren&rsquo;t three tools here — they&rsquo;re one graph, which
          is how every entry point ends up in the same system. Every point is work by a
          virtual employee; every line is what it learned from the one before.
        </p>
      </div>

      <ol className="mt-12 grid gap-8 md:grid-cols-3">
        {STEPS.map((step) => (
          <li key={step.title}>
            <span
              className="inline-flex h-3 w-3 rounded-full"
              style={{ backgroundColor: step.color }}
              aria-hidden
            />
            <h3 className="mt-4 text-xl">{step.title}</h3>
            <p className="mt-2 leading-relaxed text-muted-foreground">{step.body}</p>
          </li>
        ))}
      </ol>

      <figure className="mt-14">
        <div className="rounded-xl border border-border bg-surface/50 p-4 sm:p-8">
          <OrgGraph className="h-auto w-full" />
        </div>
        <figcaption className="mt-6 flex flex-wrap gap-x-6 gap-y-3">
          {LEGEND.map((kind) => (
            <span key={kind} className="flex items-center gap-2 text-sm text-muted-foreground">
              <span
                className="h-2.5 w-2.5 rounded-full"
                style={{ backgroundColor: KIND_COLOR[kind] }}
              />
              {KIND_LABEL[kind]}
            </span>
          ))}
        </figcaption>
      </figure>
    </section>
  )
}
