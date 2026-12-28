import { useSiteState } from '@/lib/site-state'

export function Dogfood() {
  const { openSdr, openEarlyAccess } = useSiteState()

  return (
    <section id="sdr-live" className="scroll-mt-20 border-t border-border bg-surface/40">
      <div className="mx-auto max-w-6xl px-6 py-24">
        <div className="mx-auto max-w-2xl text-center">
          <span className="inline-flex items-center justify-center gap-2 text-sm text-muted-foreground">
            <span className="relative flex h-2 w-2">
              <span className="node-glow absolute inline-flex h-full w-full rounded-full bg-node-agent-specialist" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-node-agent-specialist" />
            </span>
            Inbound salesperson, live now
          </span>
          <h2 className="mt-4 text-3xl sm:text-4xl">Talk to the salesperson that works here</h2>
          <p className="mt-5 text-lg leading-relaxed text-muted-foreground">
            Start a live video call with our inbound SDR — the same kind of virtual employee
            you&rsquo;d land with first. It works from our enablement playbook, answers on SDR
            automation, the path into product, pricing, or fit, and logs the call into the
            graph like a real prospect conversation. This is the conversion, not a recorded demo.
          </p>
        </div>

        <div
          className="mx-auto mt-10 max-w-3xl overflow-hidden rounded-2xl border bg-surface-raised"
          style={{
            borderColor: 'var(--node-agent-specialist)',
            boxShadow: '0 0 0 1px var(--node-agent-specialist) inset',
          }}
        >
          <div className="flex flex-col items-center gap-5 px-6 py-12 text-center sm:py-16">
            <p className="max-w-sm text-muted-foreground">
              The call opens full screen so you can actually see who you&rsquo;re talking to.
              Usually under five minutes.
            </p>
            <div className="flex flex-wrap items-center justify-center gap-3">
              <button
                type="button"
                onClick={openSdr}
                className="inline-flex items-center gap-2 rounded-lg bg-brand px-6 py-3 text-base font-medium text-brand-foreground transition-opacity hover:opacity-90"
              >
                <span className="relative flex h-2.5 w-2.5">
                  <span className="node-glow absolute inline-flex h-full w-full rounded-full bg-node-agent-specialist" />
                  <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-node-agent-specialist" />
                </span>
                Start the live call
              </button>
              <button
                type="button"
                onClick={() => openEarlyAccess()}
                className="rounded-lg border border-border-strong px-6 py-3 text-base font-medium text-foreground transition-colors hover:bg-surface"
              >
                Request Early Access instead
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
