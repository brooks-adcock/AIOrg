import { BrandMark } from '@/components/brand-mark'

export function SiteFooter() {
  return (
    <footer className="border-t border-border">
      <div className="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-12 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-2.5">
          <BrandMark className="h-6 w-6" />
          <span className="font-display font-semibold">AIOrg</span>
          <span className="text-sm text-muted-foreground">
            — AI workforce for a coherent transformation
          </span>
        </div>
        <p className="text-sm text-muted-foreground">
          This site is run by the company it describes.
        </p>
      </div>
    </footer>
  )
}
