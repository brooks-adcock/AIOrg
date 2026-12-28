import {
  EDGES,
  KIND_COLOR,
  NODES,
  VIEWBOX,
  edgePath,
  nodeColor,
} from '@/lib/graph'

interface OrgGraphProps {
  /** Ambient = dimmed, non-interactive backdrop (hero). */
  ambient?: boolean
  className?: string
}

export function OrgGraph({ ambient = false, className }: OrgGraphProps) {
  return (
    <svg
      viewBox={`0 0 ${VIEWBOX.w} ${VIEWBOX.h}`}
      className={className}
      role={ambient ? 'presentation' : 'img'}
      aria-hidden={ambient || undefined}
      aria-label={ambient ? undefined : 'AIOrg company graph: a closed loop where calls flow through department agents into distilled knowledge, PRDs, engineering, and documentation, feeding the live inbound SDR whose own calls re-enter the org.'}
      preserveAspectRatio="xMidYMid meet"
    >
      <defs>
        <filter id="node-soft-glow" x="-120%" y="-120%" width="340%" height="340%">
          <feGaussianBlur stdDeviation="9" result="blur" />
          <feMerge>
            <feMergeNode in="blur" />
            <feMergeNode in="SourceGraphic" />
          </feMerge>
        </filter>
      </defs>

      {/* Edges: a faint base wire plus a flowing current coloured by source. */}
      <g fill="none" strokeLinecap="round">
        {EDGES.map((e) => {
          const d = edgePath(e.from, e.to)
          const color = nodeColor(e.from)
          return (
            <g key={`${e.from}-${e.to}`}>
              <path d={d} stroke={color} strokeOpacity={0.18} strokeWidth={1.5} />
              <path
                className="edge-flow"
                d={d}
                stroke={color}
                strokeOpacity={ambient ? 0.3 : 0.6}
                strokeWidth={1.75}
              />
            </g>
          )
        })}

        {/* Travelling pulses on the spine only, to keep it legible. */}
        {EDGES.filter((e) => e.pulse).map((e) => {
          const id = `pulse-${e.from}-${e.to}`
          return (
            <g key={id}>
              <path id={id} d={edgePath(e.from, e.to)} />
              <circle className="edge-pulse" r={3.5} fill={nodeColor(e.to)}>
                <animateMotion dur="2.6s" repeatCount="indefinite" rotate="auto">
                  <mpath href={`#${id}`} />
                </animateMotion>
              </circle>
            </g>
          )
        })}
      </g>

      {/* Nodes: glowing markers coloured by kind, label beneath. */}
      <g>
        {NODES.map((n) => {
          const color = KIND_COLOR[n.kind]
          return (
            <g key={n.id}>
              <circle
                className="node-glow"
                cx={n.x}
                cy={n.y}
                r={n.live ? 15 : 12}
                fill={color}
                fillOpacity={0.18}
                filter="url(#node-soft-glow)"
              />
              {n.live && (
                <circle
                  cx={n.x}
                  cy={n.y}
                  r={14}
                  fill="none"
                  stroke={color}
                  strokeOpacity={0.5}
                  strokeWidth={1.25}
                />
              )}
              <circle cx={n.x} cy={n.y} r={6.5} fill={color} />
              <circle cx={n.x} cy={n.y} r={6.5} fill="none" stroke="var(--background)" strokeWidth={1.5} />
              <text
                x={n.x}
                y={n.y + 30}
                textAnchor="middle"
                fontFamily="var(--font-display)"
                fontSize={16}
                fontWeight={500}
                fill="var(--foreground)"
                fillOpacity={ambient ? 0.55 : 0.92}
              >
                {n.label}
              </text>
            </g>
          )
        })}
      </g>
    </svg>
  )
}
