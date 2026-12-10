import { BrandMark } from '@/components/brand-mark'

const LINKS = [
  { href: '#problem', label: 'The problem' },
  { href: '#sdr', label: 'SDR' },
  { href: '#product', label: 'Into product' },
  { href: '#how', label: 'How it holds' },
  { href: '#dogfood', label: 'See it live' },
]

export function SiteNav() {
  return (
    <header className="sticky top-0 z-50 border-b border-border bg-background/80 backdrop-blur-md">
      <nav className="mx-auto flex h-16 max-w-6xl items-center justify-between px-6">
        <a href="#top" className="flex items-center gap-2.5">
          <BrandMark className="h-7 w-7" />
          <span className="font-display text-lg font-semibold tracking-tight">AIOrg</span>
        </a>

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

        <a
          href="#dogfood"
          className="rounded-lg bg-brand px-4 py-2 text-sm font-medium text-brand-foreground transition-opacity hover:opacity-90"
        >
          Start a sales call
        </a>
      </nav>
    </header>
  )
}
