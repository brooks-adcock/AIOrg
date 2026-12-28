import { BrandMark } from '@/components/brand-mark'

const CEPTION_URL = 'https://ceptionlabs.ai'

export function SiteFooter() {
  const year = new Date().getFullYear()
  return (
    <footer className="border-t border-border">
      <div className="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-12 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-2.5">
          <BrandMark className="h-6 w-6" />
          <span className="font-display font-semibold">AIOrg</span>
          <span className="text-sm text-muted-foreground">
            by{' '}
            <a
              href={CEPTION_URL}
              className="text-foreground underline-offset-4 transition-colors hover:underline"
            >
              Ception Labs
            </a>
          </span>
        </div>
        <div className="flex flex-col gap-1 text-sm text-muted-foreground sm:items-end">
          <p>AIOrg runs on &hellip; you guessed it &hellip; AIOrg.</p>
          <p>© {year} Ception Labs, LLC</p>
        </div>
      </div>
    </footer>
  )
}
