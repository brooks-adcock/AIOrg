import type { ReactNode } from 'react'
import {
  BarChart3Icon,
  Building2Icon,
  ChevronDownIcon,
  FlagIcon,
  KeyRoundIcon,
  LogOutIcon,
  MessageSquareIcon,
  PlusIcon,
  ReceiptIcon,
  ShieldIcon,
  UserIcon,
  WorkflowIcon,
  type LucideIcon,
} from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Separator } from '@/components/ui/separator'
import { useAuth } from '@/lib/auth'
import { cn } from '@/lib/utils'

export type AppView =
  | 'map'
  | 'secrets'
  | 'flags'
  | 'crm'
  | 'reports'
  | 'access'
  | 'billing'

interface NavItem {
  icon: LucideIcon
  label: string
  view?: AppView
  gate?: 'secrets' | 'admin'
}

type NavEntry = NavItem | { divider: true }

const NAV: NavEntry[] = [
  { icon: WorkflowIcon, label: 'Operational Map', view: 'map' },
  {
    icon: KeyRoundIcon,
    label: 'Connection Secrets',
    view: 'secrets',
    gate: 'secrets',
  },
  { icon: FlagIcon, label: 'Red Flags', view: 'flags' },
  { icon: Building2Icon, label: 'Accounts & Prospects', view: 'crm' },
  { icon: BarChart3Icon, label: 'Reports', view: 'reports' },
  { divider: true },
  { icon: ShieldIcon, label: 'Users & Access', view: 'access' },
  { icon: ReceiptIcon, label: 'Usage & Billing', view: 'billing' },
]

const SUBTITLE: Record<AppView, string> = {
  map: 'Default org graph',
  secrets: 'Connection Secrets',
  flags: 'Red Flags',
  crm: 'Accounts & Prospects',
  reports: 'Reports',
  access: 'Users & Access',
  billing: 'Usage & Billing',
}

/** App chrome: top bar + left rail. `children` fills the work area. */
export function AppShell({
  children,
  activeView,
  onSelectView,
  canManageSecrets = true,
  isAdmin = true,
  chatOpen = false,
  onToggleChat,
  rightSidebar,
}: {
  children: ReactNode
  activeView: AppView
  onSelectView: (view: AppView) => void
  canManageSecrets?: boolean
  isAdmin?: boolean
  chatOpen?: boolean
  onToggleChat?: () => void
  rightSidebar?: ReactNode
}) {
  const {
    authMode,
    activeTenantSlug,
    activeUserId,
    activeEmail,
    activeGroupSlug,
    allowSelfSignup,
    devPersonas,
    devTenants,
    selectPersona,
    selectTenant,
    signOut,
    refreshDevPersonas,
    openNewWorkspace,
  } = useAuth()

  const tenantOptions =
    devTenants.length > 0
      ? devTenants
      : activeTenantSlug
        ? [{ id: activeTenantSlug, slug: activeTenantSlug, name: activeTenantSlug }]
        : []

  const navItems = NAV.filter((item) => {
    if ('divider' in item) return true
    if (item.gate === 'secrets' && !canManageSecrets) return false
    if (item.gate === 'admin' && !isAdmin) return false
    return true
  })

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
        <div className="ml-auto flex items-center gap-2">
          <Badge
            variant="outline"
            data-testid="active-tenant-badge"
            className="gap-1 font-mono text-xs"
          >
            <Building2Icon className="size-3" />
            {activeTenantSlug}
          </Badge>
          <DropdownMenu
            onOpenChange={(open) => {
              if (open && authMode === 'dev_bypass') void refreshDevPersonas()
            }}
          >
            <DropdownMenuTrigger asChild>
              <Button
                data-testid="user-dev-switcher"
                type="button"
                size="sm"
                variant="outline"
                className="gap-1.5"
              >
                <UserIcon className="size-3.5" />
                <span className="max-w-36 truncate text-xs">{activeEmail || activeUserId}</span>
                <ChevronDownIcon className="size-3.5 text-muted-foreground" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="max-h-96 w-64 overflow-y-auto">
              <DropdownMenuLabel className="flex flex-col gap-0.5 font-normal">
                <span className="truncate text-sm font-medium">{activeEmail || activeUserId}</span>
                <span className="truncate font-mono text-xs text-muted-foreground">
                  {activeTenantSlug}
                </span>
                <span className="text-xs text-muted-foreground">
                  {activeGroupSlug || (isAdmin ? 'Admin' : 'Member')}
                </span>
              </DropdownMenuLabel>
              {authMode === 'dev_bypass' ? (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuLabel className="text-xs text-muted-foreground">
                    Persona
                  </DropdownMenuLabel>
                  <DropdownMenuRadioGroup
                    value={activeUserId}
                    onValueChange={(uid) => {
                      const found = devPersonas.find((p) => p.user_id === uid)
                      if (found) selectPersona(found)
                    }}
                  >
                    {devPersonas.map((p) => (
                      <DropdownMenuRadioItem
                        key={p.user_id}
                        value={p.user_id}
                        data-testid={`dev-persona-${p.user_id}`}
                      >
                        {p.label}
                      </DropdownMenuRadioItem>
                    ))}
                  </DropdownMenuRadioGroup>
                  <DropdownMenuSeparator />
                  <DropdownMenuLabel className="text-xs text-muted-foreground">
                    Tenant
                  </DropdownMenuLabel>
                  <DropdownMenuRadioGroup
                    value={activeTenantSlug}
                    onValueChange={(slug) => selectTenant(slug)}
                  >
                    {tenantOptions.map((t) => (
                      <DropdownMenuRadioItem
                        key={t.slug}
                        value={t.slug}
                        data-testid={`dev-tenant-${t.slug}`}
                      >
                        <span className="flex flex-col gap-0">
                          <span>{t.name}</span>
                          <span className="font-mono text-xs text-muted-foreground">{t.slug}</span>
                        </span>
                      </DropdownMenuRadioItem>
                    ))}
                  </DropdownMenuRadioGroup>
                </>
              ) : null}
              {allowSelfSignup ? (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    data-testid="new-workspace-button"
                    onSelect={() => openNewWorkspace()}
                  >
                    <PlusIcon className="size-4" />
                    New Workspace
                  </DropdownMenuItem>
                </>
              ) : null}
              <DropdownMenuSeparator />
              <DropdownMenuItem data-testid="sign-out-button" onSelect={() => signOut()}>
                <LogOutIcon className="size-4" />
                Sign Out
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          {onToggleChat ? (
            <Button
              data-testid="chat-toggle-btn"
              type="button"
              size="sm"
              variant={chatOpen ? 'secondary' : 'ghost'}
              onClick={onToggleChat}
              className="gap-1.5"
            >
              <MessageSquareIcon className="size-4" />
              <span>Chat</span>
              <kbd className="hidden rounded border border-border bg-muted px-1 font-mono text-xs text-muted-foreground sm:inline">
                ⌘J
              </kbd>
            </Button>
          ) : null}
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <nav className="flex w-60 shrink-0 flex-col gap-1 border-r border-border bg-sidebar p-2">
          {navItems.map((item, index) =>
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
        {rightSidebar}
      </div>
    </div>
  )
}