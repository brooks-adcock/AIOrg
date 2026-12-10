import type { ReactNode } from 'react'
import {
  BarChart3Icon,
  Building2Icon,
  FlagIcon,
  PlugIcon,
  ReceiptIcon,
  WorkflowIcon,
  type LucideIcon,
} from 'lucide-react'

import { ThemeToggle } from '@/components/theme-toggle'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { cn } from '@/lib/utils'

export type AppView = 'map' | 'crm' | 'reports'

interface NavItem {
  icon: LucideIcon
  label: string
  view?: AppView
}

type NavEntry = NavItem | { divider: true }

const NAV: NavEntry[] = [
  { icon: WorkflowIcon, label: 'Operational Map', view: 'map' },
  { icon: PlugIcon, label: 'Connectors' },
  { icon: FlagIcon, label: 'Red Flags' },
  { icon: Building2Icon, label: 'Accounts & Prospects', view: 'crm' },
  { icon: BarChart3Icon, label: 'Reports', view: 'reports' },
  { divider: true },
  { icon: ReceiptIcon, label: 'Usage & Billing' },
]

const SUBTITLE: Record<AppView, string> = {
  map: 'Default org graph',
  crm: 'Accounts & Prospects',
  reports: 'Reports',
}

/** App chrome: top bar + left rail. `children` fills the work area. */
export function AppShell({
  children,
  activeView,
  onSelectView,
}: {
  children: ReactNode
  activeView: AppView
  onSelectView: (view: AppView) => void
}) {
  return (
    <div className="flex h-dvh flex-col bg-background text-foreground">
      <header className="flex h-14 shrink-0 items-center gap-3 border-b border-border px-4">
        <div className="flex items-center gap-2">
          <div className="grid size-7 place-items-center rounded-md bg-primary text-primary-foreground">
            <WorkflowIcon className="size-4" />
          </div>
          <span className="text-sm font-semibold">AIOrg</span>
        </div>
        <Separator orientation="vertical" className="h-5" />
        <span className="text-sm text-muted-foreground">{SUBTITLE[activeView]}</span>
        <div className="ml-auto flex items-center gap-1">
          <ThemeToggle />
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <nav className="flex w-60 shrink-0 flex-col gap-1 border-r border-border bg-sidebar p-2">
          {NAV.map((item, index) =>
            'divider' in item ? (
              <Separator key={`divider-${index}`} className="my-1" />
            ) : (
              <Button
                key={item.label}
                variant={
                  item.view && activeView === item.view ? 'secondary' : 'ghost'
                }
                className={cn(
                  'w-full justify-start gap-2',
                  !(item.view && activeView === item.view) && 'text-muted-foreground',
                )}
                onClick={item.view ? () => onSelectView(item.view!) : undefined}
                type="button"
              >
                <item.icon className="size-4" />
                {item.label}
              </Button>
            ),
          )}
        </nav>

        <main className="min-w-0 flex-1">{children}</main>
      </div>
    </div>
  )
}