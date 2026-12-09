const STEPS = [
  {
    color: 'var(--node-connector)',
    title: 'It listens to everything',
    body: 'Customer calls, prospect calls, and internal meetings come in from the tools you already use — Gong, Meet, Salesforce, Jira. Most of your company never hears these; AIOrg hears every one.',
  },
  {
    color: 'var(--node-agent-llm)',
    title: 'A virtual team does the work',
    body: 'Each virtual employee has a job. One reads the calls. One turns what was learned into research. One writes the product plan. One breaks it into engineering work. Each builds on the last, so nothing is re-learned and nothing is forgotten.',
  },
  {
    color: 'var(--node-document)',
    title: 'Everything shows its work',
    body: 'Every conclusion carries the evidence behind it, down to the moment in the call it came from. When a customer changes their mind, everything built on the old answer updates.',
  },
  {
    color: 'var(--node-agent-specialist)',
    title: 'You stay in command',
    body: 'AIOrg runs on its own, but nothing it does is hidden. Watch any decision, redirect it, or roll it back — and finished work lands in the tools your teams already use.',
  },
]

export function HowItWorks() {
  return (
    <section id="how" className="scroll-mt-20 border-y border-border bg-surface/40">
      <div className="mx-auto max-w-6xl px-6 py-24">
        <div className="max-w-2xl">
          <h2 className="text-3xl sm:text-4xl">From a customer’s words to shipped product</h2>
          <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
            Your customers tell you what to build every day, on calls most of your
            company never hears. AIOrg hears every one and turns what it hears into
            work — around the clock, with your people steering.
          </p>
        </div>

        <ol className="mt-14 space-y-10">
          {STEPS.map((step, i) => (
            <li key={step.title} className="relative flex gap-6 pb-10 last:pb-0">
              {/* Rail connecting the steps, echoing a graph edge. */}
              {i < STEPS.length - 1 && (
                <span
                  className="absolute left-5 top-11 h-[calc(100%-1.5rem)] w-px"
                  style={{ background: 'var(--border-strong)' }}
                  aria-hidden
                />
              )}
              <span
                className="relative z-10 flex h-10 w-10 shrink-0 items-center justify-center rounded-full font-display text-sm font-semibold"
                style={{
                  color: step.color,
                  background: 'var(--background)',
                  boxShadow: `inset 0 0 0 1.5px ${step.color}`,
                }}
              >
                {i + 1}
              </span>
              <div className="pt-1.5">
                <h3 className="text-xl">{step.title}</h3>
                <p className="mt-2 max-w-xl leading-relaxed text-muted-foreground">
                  {step.body}
                </p>
              </div>
            </li>
          ))}
        </ol>
      </div>
    </section>
  )
}
