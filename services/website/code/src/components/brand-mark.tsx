interface BrandMarkProps {
  className?: string
}

/** A tiny three-node graph glyph: the holistic company view, in miniature. */
export function BrandMark({ className }: BrandMarkProps) {
  return (
    <svg
      viewBox="0 0 28 28"
      className={className}
      role="img"
      aria-label="AIOrg"
      fill="none"
    >
      <line x1="6" y1="8" x2="20" y2="6" stroke="var(--node-connector)" strokeWidth="1.5" strokeOpacity="0.7" />
      <line x1="6" y1="8" x2="14" y2="21" stroke="var(--node-document)" strokeWidth="1.5" strokeOpacity="0.7" />
      <line x1="20" y1="6" x2="14" y2="21" stroke="var(--node-agent-llm)" strokeWidth="1.5" strokeOpacity="0.7" />
      <circle cx="6" cy="8" r="3.4" fill="var(--node-connector)" />
      <circle cx="20" cy="6" r="3.4" fill="var(--node-document)" />
      <circle cx="14" cy="21" r="3.4" fill="var(--node-agent-llm)" />
    </svg>
  )
}
