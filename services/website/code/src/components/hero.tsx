import { OrgGraph } from '@/components/org-graph'

export function Hero() {
  return (
    <section id="top" className="relative overflow-hidden">
      {/* Ambient company graph, faded toward the text on the left. */}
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
          <a
            href="#dogfood"
            className="hero-rise inline-flex items-center gap-2 rounded-full border border-border-strong bg-surface/70 px-3 py-1 text-sm text-muted-foreground backdrop-blur"
            style={{ animationDelay: '0ms' }}
          >
            <span className="relative flex h-2 w-2">
              <span className="node-glow absolute inline-flex h-full w-full rounded-full bg-node-agent-specialist" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-node-agent-specialist" />
            </span>
            We run our own company this way
          </a>

          <h1
            className="hero-rise mt-6 text-5xl leading-[1.04] sm:text-6xl"
            style={{ animationDelay: '80ms' }}
          >
            Your whole software company, rebuilt for AI. You’re still in command.
          </h1>

          <p
            className="hero-rise mt-6 max-w-lg text-lg leading-relaxed text-muted-foreground"
            style={{ animationDelay: '160ms' }}
          >
            Not another pilot. Not a chatbot in every corner. AIOrg re-imagines the
            entire operation — from the first sales call through product development to
            customer support — working every hour of every day. It does the work. You
            see all of it, and you can overrule any of it.
          </p>

          <div
            className="hero-rise mt-9 flex flex-wrap items-center gap-3"
            style={{ animationDelay: '240ms' }}
          >
            <a
              href="#dogfood"
              className="rounded-lg bg-brand px-5 py-2.5 font-medium text-brand-foreground transition-opacity hover:opacity-90"
            >
              Talk to AIOrg
            </a>
            <a
              href="#graph"
              className="rounded-lg border border-border-strong px-5 py-2.5 font-medium text-foreground transition-colors hover:bg-surface"
            >
              See the whole company
            </a>
          </div>
        </div>
      </div>
    </section>
  )
}
