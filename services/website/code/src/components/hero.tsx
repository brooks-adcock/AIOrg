import { OrgGraph } from '@/components/org-graph'
import { useSiteState } from '@/lib/site-state'

export function Hero() {
  const { openEarlyAccess, openSdr } = useSiteState()

  return (
    <section id="top" className="relative overflow-hidden">
      <div
        className="pointer-events-none absolute inset-y-0 right-0 hidden w-[72%] lg:block"
        style={{
          maskImage: 'linear-gradient(to right, transparent, black 38%)',
          WebkitMaskImage: 'linear-gradient(to right, transparent, black 38%)',
        }}
      >
        <OrgGraph ambient className="h-full w-full" />
      </div>
      <div
        className="pointer-events-none absolute inset-0"
        style={{
          background:
            'radial-gradient(60% 50% at 15% 30%, oklch(0.66 0.19 272 / 0.16), transparent)',
        }}
      />

      <div className="relative mx-auto max-w-6xl px-6 pb-24 pt-20 lg:pb-32 lg:pt-28">
        <div className="max-w-xl">
          <span
            className="hero-rise inline-flex items-center gap-2 rounded-full border border-border-strong bg-surface/70 px-3 py-1 text-sm text-muted-foreground backdrop-blur"
            style={{ animationDelay: '0ms' }}
          >
            Early Access · AI transformation for software companies
          </span>

          <h1
            className="hero-rise mt-6 text-5xl leading-[1.04] sm:text-6xl"
            style={{ animationDelay: '80ms' }}
          >
            Your software company, running on an AI workforce you command.
          </h1>

          <p
            className="hero-rise mt-6 max-w-lg text-lg leading-relaxed text-muted-foreground"
            style={{ animationDelay: '160ms' }}
          >
            AIOrg re-imagines sales, product, and support as one AI organization —
            running around the clock, end to end. Every customer and prospect
            conversation becomes research, ranked roadmap, and resolved tickets, each
            traceable to the call it came from. You keep final authority over all of it.
          </p>

          <div
            className="hero-rise mt-9 flex flex-wrap items-center gap-3"
            style={{ animationDelay: '240ms' }}
          >
            <button
              type="button"
              onClick={() => openEarlyAccess()}
              className="rounded-lg bg-brand px-5 py-2.5 font-medium text-brand-foreground transition-opacity hover:opacity-90"
            >
              Request Early Access
            </button>
            <button
              type="button"
              onClick={openSdr}
              className="inline-flex items-center gap-2 rounded-lg border border-border-strong px-5 py-2.5 font-medium text-foreground transition-colors hover:bg-surface"
            >
              <span className="relative flex h-2 w-2">
                <span className="node-glow absolute inline-flex h-full w-full rounded-full bg-node-agent-specialist" />
                <span className="relative inline-flex h-2 w-2 rounded-full bg-node-agent-specialist" />
              </span>
              Talk to our AI SDR — live
            </button>
          </div>
        </div>
      </div>
    </section>
  )
}
