const WINS = [
  {
    title: 'A/B the role, not the headcount',
    body: 'Run SPICED against BANT (or your own playbook), measure which variant books and qualifies, and ship the winner without hiring another pod.',
  },
  {
    title: 'Perfect product knowledge',
    body: 'The virtual SDR works from the same enablement context every time — pricing, ICP, objections — instead of whatever the last standup covered.',
  },
  {
    title: 'Perfect data entry',
    body: 'Qualification and notes land in the graph the way a real prospect call should: structured, complete, and usable downstream.',
  },
]

export function LandSdr() {
  return (
    <section id="sdr" className="mx-auto max-w-6xl scroll-mt-20 px-6 py-24">
      <div className="max-w-2xl">
        <h2 className="text-3xl sm:text-4xl">Land where the labor hurts: SDR and BDR</h2>
        <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
          RevOps and sales leaders feel this first. Automate the high-cost,
          low-yield top of funnel with a virtual employee you can watch, A/B, and
          override — then expand from there.
        </p>
      </div>

      <ul className="mt-14 space-y-10">
        {WINS.map((w, i) => (
          <li key={w.title} className="relative flex gap-6">
            <span
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full font-display text-sm font-semibold"
              style={{
                color: 'var(--node-agent-specialist)',
                background: 'var(--background)',
                boxShadow: 'inset 0 0 0 1.5px var(--node-agent-specialist)',
              }}
            >
              {i + 1}
            </span>
            <div className="pt-1.5">
              <h3 className="text-xl">{w.title}</h3>
              <p className="mt-2 max-w-xl leading-relaxed text-muted-foreground">{w.body}</p>
            </div>
          </li>
        ))}
      </ul>

      <div className="mt-14">
        <a
          href="#dogfood"
          className="inline-flex rounded-lg bg-brand px-5 py-2.5 font-medium text-brand-foreground transition-opacity hover:opacity-90"
        >
          Start a sales call
        </a>
        <p className="mt-3 text-sm text-muted-foreground">
          Talk to the inbound SDR that runs on this site.
        </p>
      </div>
    </section>
  )
}
