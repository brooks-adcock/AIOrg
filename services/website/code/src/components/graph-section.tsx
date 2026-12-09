import { KIND_COLOR, KIND_LABEL, LEGEND } from '@/lib/graph'
import { OrgGraph } from '@/components/org-graph'

export function GraphSection() {
  return (
    <section id="graph" className="mx-auto max-w-6xl scroll-mt-20 px-6 py-24">
      <div className="max-w-2xl">
        <h2 className="text-3xl sm:text-4xl">One company. Not forty pilots.</h2>
        <p className="mt-4 text-lg leading-relaxed text-muted-foreground">
          Most AI efforts are islands: a tool for sales, a tool for support, a tool for
          engineering, none of them speaking to each other. This is the opposite. Every
          point here is real work being done by a virtual employee, and every line is
          what it learned from the one before. What a prospect says on a sales call
          shapes the research. The research shapes the plan. The plan becomes the work
          your engineers build. It is one organization, and it is all connected.
        </p>
      </div>

      <figure className="mt-10">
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
