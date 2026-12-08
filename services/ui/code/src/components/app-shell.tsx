import type { ReactNode } from 'react'
import {
  ClockIcon,
  InboxIcon,
  LayoutGridIcon,
  NetworkIcon,
  PlayIcon,
  WorkflowIcon,
  type LucideIcon,
} from 'lucide-react'

import { ThemeToggle } from '@/components/theme-toggle'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { cn } from '@/lib/utils'

interface NavItem {
  icon: LucideIcon
  label: string
  active?: boolean
}

const NAV: NavItem[] = [
  { icon: WorkflowIcon, label: 'Graph', active: true },
  { icon: LayoutGridIcon, label: 'Contexts' },
  { icon: NetworkIcon, label: 'Agents' },
  { icon: InboxIcon, label: 'Review' },
  { icon: PlayIcon, label: 'Runs' },
  { icon: ClockIcon, label: 'History' },
]

/** App chrome: top bar + left rail. `children` fills the work area. */
export function AppShell({ children }: { children: ReactNode }) {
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
        <span className="text-sm text-muted-foreground">Default org graph</span>
        <div className="ml-auto flex items-center gap-1">
          <ThemeToggle />
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <nav className="flex w-52 shrink-0 flex-col gap-1 border-r border-border bg-sidebar p-2">
          {NAV.map((item) => (
            <Button
              key={item.label}
              variant={item.active ? 'secondary' : 'ghost'}
              className={cn('justify-start gap-2', !item.active && 'text-muted-foreground')}
            >
              <item.icon className="size-4" />
              {item.label}
            </Button>
          ))}
        </nav>

        <main className="min-w-0 flex-1">{children}</main>
      </div>
    </div>
  )
}
