import { BrandMark } from '@/components/brand-mark'
import { useSiteState } from '@/lib/site-state'

const LINKS = [
  { href: '#problem', label: 'The problem' },
  { href: '#sales', label: 'Sales' },
  { href: '#product', label: 'Product' },
  { href: '#cx', label: 'CX' },
  { href: '#sdr-live', label: 'Live SDR' },
]

export function SiteNav() {
  const { openEarlyAccess } = useSiteState()

  return (
    <header className="sticky top-0 z-50 border-b border-border bg-background/80 backdrop-blur-md">
      <nav className="mx-auto flex h-16 max-w-6xl items-center justify-between px-6">
        <div className="flex items-baseline gap-2">
          <a href="#top" className="flex items-center gap-2.5">
            <BrandMark className="h-7 w-7 self-center" />
            <span className="font-display text-lg font-semibold tracking-tight">AIOrg</span>
          </a>
          <a
            href="https://ceptionlabs.ai"
            className="hidden text-sm text-muted-foreground transition-colors hover:text-foreground sm:inline"
          >
            by Ception Labs
          </a>
        </div>

        <div className="hidden items-center gap-8 md:flex">
          {LINKS.map((l) => (
            <a
              key={l.href}
              href={l.href}
              className="text-sm text-muted-foreground transition-colors hover:text-foreground"
            >
              {l.label}
            </a>
          ))}
        </div>

        <button
          type="button"
          onClick={() => openEarlyAccess()}
          className="rounded-lg bg-brand px-4 py-2 text-sm font-medium text-brand-foreground transition-opacity hover:opacity-90"
        >
          Request Early Access
        </button>
      </nav>
    </header>
  )
}
