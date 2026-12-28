import { useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  CheckIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  CopyIcon,
  ExternalLinkIcon,
  PlusIcon,
  Trash2Icon,
  XIcon,
} from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { cn } from '@/lib/utils'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'
const mcpServerUrl = `${apiBase}/mcp`

const DEPARTMENTS = ['sales', 'marketing', 'cx', 'product', 'engineering', 'operations'] as const
const PERMISSION_LEVELS = ['minimum', 'view', 'edit', 'admin'] as const
const ACCESS_POLICY_LEVELS = ['disabled', 'read_only', 'read_write'] as const
const HTTP_METHODS = ['get', 'post', 'put', 'patch', 'delete', 'head', 'options'] as const

type Department = (typeof DEPARTMENTS)[number]
type PermissionLevel = (typeof PERMISSION_LEVELS)[number]
type AccessPolicyLevel = (typeof ACCESS_POLICY_LEVELS)[number]
type TokenScope = 'read_only' | 'read_write'

const DEPARTMENT_LABEL: Record<Department, string> = {
  sales: 'Sales',
  marketing: 'Marketing',
  cx: 'CX',
  product: 'Product',
  engineering: 'Engineering',
  operations: 'Operations',
}

const PERMISSION_LABEL: Record<PermissionLevel, string> = {
  minimum: 'Minimum',
  view: 'View',
  edit: 'Edit',
  admin: 'Admin',
}

const POLICY_LABEL: Record<AccessPolicyLevel, string> = {
  disabled: 'Disabled',
  read_only: 'Read-Only',
  read_write: 'Read & Write',
}

const SCOPE_LABEL: Record<TokenScope, string> = {
  read_only: 'Read-Only',
  read_write: 'Read & Write',
}

const selectClassName =
  'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50'

const tableHeadClass = 'border-b border-border text-left text-xs text-muted-foreground'
const tableCellClass = 'border-b border-border py-2 align-top'

type RbacMeResponse = {
  user_id?: string
  email?: string
  actor_id?: string
  is_admin: boolean
  can_manage_secrets: boolean
  groups: Array<{ id: string; slug: string; name: string }>
  swimlane_permissions?: Record<string, PermissionLevel>
}

export type RbacGroup = {
  id: string
  slug: string
  name: string
  description: string | null
  idp_group_name?: string | null
  is_tenant_admin: boolean
  can_manage_secrets: boolean
  member_user_ids: string[]
  swimlane_permissions: Record<string, PermissionLevel>
}

type ApiRbacGroup = {
  id: string
  slug: string
  name: string
  description: string | null
  idp_group_name?: string | null
  is_tenant_admin: boolean
  can_manage_secrets: boolean
  members: string[]
  swimlane_permissions: Record<string, string>
}

type GroupDraft = {
  name: string
  description: string
  idp_group_name: string
  is_tenant_admin: boolean
  can_manage_secrets: boolean
  member_user_ids: string[]
  swimlane_permissions: Record<Department, PermissionLevel>
}

type RbacUserRow = {
  user_id: string
  email?: string | null
  display_name?: string | null
  status?: string
  last_seen_at?: string | null
  groups: Array<{ id: string; slug: string; name: string; is_tenant_admin?: boolean }>
}

type RbacInvitation = {
  id: string
  email: string
  group_ids: string[]
  group_names?: string[]
  group_slugs?: string[]
  status: string
  invite_url?: string | null
  expires_at?: string | null
  created_at?: string | null
}

type SsoStrategy = 'oidc' | 'samlp' | 'waad' | 'google-apps' | 'okta'

type SsoConnection = {
  id: string
  auth0_connection_id: string
  name: string
  display_name: string
  strategy: SsoStrategy
  domains: string[]
  show_as_button: boolean
  assign_membership_on_login: boolean
  status: 'pending_setup' | 'active' | 'disabled' | string
  ticket_url?: string | null
  ticket_expires_at?: string | null
  created_at?: string | null
}

const SSO_STRATEGY_LABEL: Record<SsoStrategy, string> = {
  oidc: 'OIDC',
  samlp: 'SAML',
  okta: 'Okta',
  waad: 'Microsoft Entra ID',
  'google-apps': 'Google Workspace',
}

type AccessPoliciesResponse = {
  mcp_policy: AccessPolicyLevel
  api_policy: AccessPolicyLevel
  is_admin: boolean
}

type OAuthGrant = {
  id: string
  client_id: string
  client_name: string
  user_id: string
  group_slugs: string[]
  scope: TokenScope
  masked_hint: string
  last_used_at: string | null
  expires_at: string | null
  revoked_at: string | null
  created_at: string
  is_active: boolean
}

type ApiKey = {
  id: string
  user_id: string
  group_slugs: string[]
  name: string
  scope: TokenScope
  masked_hint: string
  last_used_at: string | null
  expires_at: string | null
  revoked_at: string | null
  created_at: string
  is_active: boolean
  token?: string
}

type OpenApiOperation = {
  summary?: string
  description?: string
  tags?: string[]
  parameters?: unknown
  requestBody?: unknown
}

type OpenApiSpec = {
  openapi?: string
  paths?: Record<string, Partial<Record<(typeof HTTP_METHODS)[number], OpenApiOperation>>>
}

type FlatOpenApiEndpoint = {
  path: string
  method: string
  operation: OpenApiOperation
}

type TryResult = {
  status: number
  body: string
}

function queryErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

async function parseApiError(res: Response): Promise<string> {
  const data = (await res.json()) as { detail?: string }
  return data.detail || `HTTP ${res.status}`
}

function mapGroup(row: ApiRbacGroup): RbacGroup {
  return {
    id: row.id,
    slug: row.slug,
    name: row.name,
    description: row.description,
    idp_group_name: row.idp_group_name ?? null,
    is_tenant_admin: row.is_tenant_admin,
    can_manage_secrets: row.can_manage_secrets,
    member_user_ids: row.members ?? [],
    swimlane_permissions: row.swimlane_permissions as Record<string, PermissionLevel>,
  }
}

function defaultSwimlanePermissions(
  source?: Record<string, PermissionLevel | string>,
): Record<Department, PermissionLevel> {
  const out = {} as Record<Department, PermissionLevel>
  for (const dept of DEPARTMENTS) {
    const level = source?.[dept]
    out[dept] =
      level && PERMISSION_LEVELS.includes(level as PermissionLevel)
        ? (level as PermissionLevel)
        : 'minimum'
  }
  return out
}

function draftFromGroup(group: RbacGroup): GroupDraft {
  return {
    name: group.name,
    description: group.description ?? '',
    idp_group_name: group.idp_group_name ?? '',
    is_tenant_admin: group.is_tenant_admin,
    can_manage_secrets: group.can_manage_secrets,
    member_user_ids: [...group.member_user_ids],
    swimlane_permissions: defaultSwimlanePermissions(group.swimlane_permissions),
  }
}

function slugify(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
}

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString()
}

function buildCursorMcpDeeplink(): string {
  const config = btoa(JSON.stringify({ url: mcpServerUrl }))
  return `cursor://anysphere.cursor-deeplink/mcp/install?name=aiorg&config=${config}`
}

function flattenOpenApiPaths(spec: OpenApiSpec): FlatOpenApiEndpoint[] {
  const paths = spec.paths ?? {}
  const out: FlatOpenApiEndpoint[] = []
  for (const [path, methods] of Object.entries(paths)) {
    for (const method of HTTP_METHODS) {
      const operation = methods?.[method]
      if (operation) {
        out.push({ path, method: method.toUpperCase(), operation })
      }
    }
  }
  return out.sort((a, b) => a.path.localeCompare(b.path) || a.method.localeCompare(b.method))
}

function endpointKey(path: string, method: string): string {
  return `${method}:${path}`
}

function canTryGet(path: string, method: string): boolean {
  return method.toUpperCase() === 'GET' && !path.includes('{')
}

async function fetchRbacMe(): Promise<RbacMeResponse> {
  const res = await fetch(`${apiBase}/v1/rbac/me`)
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as RbacMeResponse
}

async function fetchRbacGroups(): Promise<RbacGroup[]> {
  const res = await fetch(`${apiBase}/v1/rbac/groups`)
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { groups: ApiRbacGroup[] }
  return (data.groups ?? []).map(mapGroup)
}

async function fetchRbacUsers(): Promise<RbacUserRow[]> {
  const res = await fetch(`${apiBase}/v1/rbac/users`)
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { users: RbacUserRow[] }
  return data.users ?? []
}

async function fetchRbacInvitations(): Promise<RbacInvitation[]> {
  const res = await fetch(`${apiBase}/v1/rbac/invitations`)
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { invitations: RbacInvitation[] }
  return data.invitations ?? []
}

async function fetchSsoConnections(): Promise<SsoConnection[]> {
  const res = await fetch(`${apiBase}/v1/rbac/sso-connections`)
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { connections: SsoConnection[] }
  return data.connections ?? []
}

async function fetchAccessPolicies(): Promise<AccessPoliciesResponse> {
  const res = await fetch(`${apiBase}/v1/access/policies`)
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as AccessPoliciesResponse
}

async function patchAccessPolicies(body: {
  mcp_policy?: AccessPolicyLevel
  api_policy?: AccessPolicyLevel
}): Promise<AccessPoliciesResponse> {
  const res = await fetch(`${apiBase}/v1/access/policies`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(await parseApiError(res))
  const data = (await res.json()) as { mcp_policy: AccessPolicyLevel; api_policy: AccessPolicyLevel }
  return { ...data, is_admin: true }
}

async function fetchMcpGrants(scope: 'mine' | 'all'): Promise<{
  grants: OAuthGrant[]
  mcp_policy: AccessPolicyLevel
}> {
  const res = await fetch(`${apiBase}/v1/access/mcp/grants?scope=${scope}`)
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as { grants: OAuthGrant[]; mcp_policy: AccessPolicyLevel }
}

async function fetchApiKeys(scope: 'mine' | 'all'): Promise<{
  api_keys: ApiKey[]
  api_policy: AccessPolicyLevel
}> {
  const res = await fetch(`${apiBase}/v1/access/api-keys?scope=${scope}`)
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as { api_keys: ApiKey[]; api_policy: AccessPolicyLevel }
}

async function fetchOpenApiSpec(): Promise<OpenApiSpec> {
  const res = await fetch(`${apiBase}/openapi.json`)
  if (!res.ok) throw new Error(`Failed to load OpenAPI spec (HTTP ${res.status})`)
  return (await res.json()) as OpenApiSpec
}

export function UsersAccessView() {
  const queryClient = useQueryClient()
  const [createOpen, setCreateOpen] = useState(false)

  const meQuery = useQuery({ queryKey: ['rbac', 'me'], queryFn: fetchRbacMe })
  const me = meQuery.data
  const groupsQuery = useQuery({
    queryKey: ['rbac', 'groups'],
    queryFn: fetchRbacGroups,
    enabled: Boolean(me?.is_admin),
  })

  const groups = groupsQuery.data ?? []

  const identityId = me?.user_id ?? me?.actor_id ?? '—'
  const identityEmail = me?.email

  async function refreshGroups() {
    await queryClient.invalidateQueries({ queryKey: ['rbac', 'groups'] })
    await queryClient.invalidateQueries({ queryKey: ['rbac', 'me'] })
  }

  async function refreshAccess() {
    await queryClient.invalidateQueries({ queryKey: ['access'] })
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ScrollArea className="h-full">
        <div className="space-y-6 p-6">
          <div className="space-y-1">
            <h1 className="text-lg font-semibold">Users &amp; Access</h1>
            <p className="max-w-2xl text-sm text-muted-foreground">
              Manage RBAC groups, MCP OAuth grants, personal API keys, and tenant access policies.
              Per-node overrides still win over swimlane defaults where both apply.
            </p>
          </div>

          {meQuery.error ? (
            <p className="text-sm text-destructive">{queryErrorMessage(meQuery.error)}</p>
          ) : null}

          <Tabs defaultValue="groups" className="gap-4">
            <TabsList>
              <TabsTrigger value="groups">Groups &amp; Permissions</TabsTrigger>
              <TabsTrigger value="mcp">MCP Access</TabsTrigger>
              <TabsTrigger value="api">API &amp; Docs</TabsTrigger>
            </TabsList>

            <TabsContent value="groups" className="space-y-6">
              {me?.is_admin && groupsQuery.error ? (
                <p className="text-sm text-destructive">{queryErrorMessage(groupsQuery.error)}</p>
              ) : null}

              {me?.is_admin ? (
                <div className="flex justify-end">
                  <Button type="button" onClick={() => setCreateOpen(true)}>
                    <PlusIcon className="size-4" />
                    New Group
                  </Button>
                </div>
              ) : null}

              <IdentityCard
                meQuery={meQuery}
                me={me}
                identityId={identityId}
                identityEmail={identityEmail}
              />

              {me?.is_admin ? (
                <>
                  <TeamMembersCard groups={groups} />
                  <EnterpriseSsoCard />
                </>
              ) : null}

              {me?.is_admin ? (
                <div className="space-y-3">
                  <div>
                    <h2 className="text-base font-semibold">RBAC groups</h2>
                    <p className="text-sm text-muted-foreground">
                      Edit capabilities, members, and swimlane defaults. Save per group to persist.
                    </p>
                  </div>
                  {groupsQuery.isLoading ? (
                    <p className="text-sm text-muted-foreground">Loading groups…</p>
                  ) : groups.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No groups yet.</p>
                  ) : (
                    <div className="space-y-4">
                      {groups.map((group) => (
                        <GroupCard
                          key={`${group.id}:${group.name}:${group.idp_group_name ?? ''}:${group.member_user_ids.join(',')}:${JSON.stringify(group.swimlane_permissions)}`}
                          group={group}
                          onSaved={refreshGroups}
                          onDeleted={refreshGroups}
                        />
                      ))}
                    </div>
                  )}
                </div>
              ) : me ? (
                <MyAccessCard swimlanePermissions={me.swimlane_permissions} />
              ) : null}
            </TabsContent>

            <TabsContent value="mcp" className="space-y-6">
              <McpConnectCard />
              <TenantMcpPolicyCard isAdmin={Boolean(me?.is_admin)} onPolicySaved={refreshAccess} />
              <MyOAuthGrantsCard onRevoked={refreshAccess} />
              {me?.is_admin ? <OrganizationOAuthGrantsCard onRevoked={refreshAccess} /> : null}
            </TabsContent>

            <TabsContent value="api" className="space-y-6">
              <TenantApiPolicyCard isAdmin={Boolean(me?.is_admin)} onPolicySaved={refreshAccess} />
              <PersonalApiKeysCard onKeysChanged={refreshAccess} />
              {me?.is_admin ? <OrganizationApiKeysCard onRevoked={refreshAccess} /> : null}
              <OpenApiExplorerCard />
            </TabsContent>
          </Tabs>
        </div>
      </ScrollArea>

      {me?.is_admin ? (
        <NewGroupDialog open={createOpen} onOpenChange={setCreateOpen} onCreated={refreshGroups} />
      ) : null}
    </div>
  )
}

function IdentityCard({
  meQuery,
  me,
  identityId,
  identityEmail,
}: {
  meQuery: { isLoading: boolean }
  me: RbacMeResponse | undefined
  identityId: string
  identityEmail: string | undefined
}) {
  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">Auth0 SSO &amp; current identity</CardTitle>
        <CardDescription>
          Signed-in principal resolved from your IdP session (or dev bypass headers in local).
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 p-6">
        {meQuery.isLoading ? (
          <p className="text-sm text-muted-foreground">Loading identity…</p>
        ) : me ? (
          <>
            <dl className="grid gap-3 text-sm sm:grid-cols-2">
              <div>
                <dt className="text-muted-foreground">User id</dt>
                <dd className="font-mono text-xs">{identityId}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground">Email</dt>
                <dd>{identityEmail ?? '—'}</dd>
              </div>
            </dl>
            <div className="flex flex-wrap gap-2">
              {me.is_admin ? <Badge variant="secondary">Tenant Admin</Badge> : null}
              {me.can_manage_secrets ? <Badge variant="outline">Secrets Manager</Badge> : null}
              {!me.is_admin && !me.can_manage_secrets ? (
                <span className="text-sm text-muted-foreground">Standard member</span>
              ) : null}
            </div>
            <MembershipBadges memberships={me.groups} />
          </>
        ) : (
          <p className="text-sm text-muted-foreground">Identity unavailable.</p>
        )}
      </CardContent>
    </Card>
  )
}

function MyAccessCard({
  swimlanePermissions,
}: {
  swimlanePermissions?: Record<string, PermissionLevel>
}) {
  const levels = defaultSwimlanePermissions(swimlanePermissions)

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">My Access</CardTitle>
        <CardDescription>
          Effective department swimlane permissions from your group memberships. Tenant Admins
          manage group membership and swimlane defaults on the Groups tab.
        </CardDescription>
      </CardHeader>
      <CardContent className="p-6">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className={tableHeadClass}>
                <th className="py-2 pr-4 font-medium">Department</th>
                <th className="py-2 font-medium">Permission</th>
              </tr>
            </thead>
            <tbody>
              {DEPARTMENTS.map((dept) => (
                <tr key={dept}>
                  <td className={cn(tableCellClass, 'pr-4')}>{DEPARTMENT_LABEL[dept]}</td>
                  <td className={tableCellClass}>
                    <Badge variant="outline">{PERMISSION_LABEL[levels[dept]]}</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </CardContent>
    </Card>
  )
}

function PolicyLevelToggle({
  value,
  onChange,
  disabled,
  saving,
}: {
  value: AccessPolicyLevel
  onChange: (next: AccessPolicyLevel) => void
  disabled?: boolean
  saving?: boolean
}) {
  return (
    <div className="flex flex-wrap gap-2">
      {ACCESS_POLICY_LEVELS.map((level) => (
        <Button
          key={level}
          type="button"
          size="sm"
          variant={value === level ? 'default' : 'outline'}
          disabled={disabled || saving}
          onClick={() => onChange(level)}
        >
          {POLICY_LABEL[level]}
        </Button>
      ))}
    </div>
  )
}

function PolicyBadge({ policy }: { policy: AccessPolicyLevel }) {
  return <Badge variant="secondary">{POLICY_LABEL[policy]}</Badge>
}

function ScopeBadge({ scope }: { scope: TokenScope }) {
  return <Badge variant="outline">{SCOPE_LABEL[scope]}</Badge>
}

function StatusBadge({ active }: { active: boolean }) {
  return (
    <Badge variant={active ? 'secondary' : 'outline'}>{active ? 'Active' : 'Revoked'}</Badge>
  )
}

function CopyTextButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)

  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 2000)
    } catch {
      setCopied(false)
    }
  }

  return (
    <Button type="button" size="sm" variant="outline" onClick={copy}>
      {copied ? <CheckIcon className="size-4" /> : <CopyIcon className="size-4" />}
      {copied ? 'Copied' : label}
    </Button>
  )
}

function McpConnectCard() {
  const cursorDeeplink = useMemo(() => buildCursorMcpDeeplink(), [])

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">Connect MCP clients</CardTitle>
        <CardDescription>
          Use the AIOrg MCP server URL in Cursor, Claude, ChatGPT, or other MCP hosts. Clients
          authenticate automatically via Tier 2 OAuth 2.1 + PKCE discovery at{' '}
          <span className="font-mono text-xs">/.well-known/oauth-protected-resource</span>.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 p-6">
        <div className="space-y-2">
          <Label htmlFor="mcp-server-url">MCP server URL</Label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <Input id="mcp-server-url" readOnly value={mcpServerUrl} className="font-mono text-xs" />
            <CopyTextButton text={mcpServerUrl} label="Copy MCP URL" />
          </div>
        </div>
        <Button type="button" variant="secondary" asChild>
          <a href={cursorDeeplink}>Connect in Cursor</a>
        </Button>
      </CardContent>
    </Card>
  )
}

function TenantMcpPolicyCard({
  isAdmin,
  onPolicySaved,
}: {
  isAdmin: boolean
  onPolicySaved: () => Promise<void>
}) {
  const policiesQuery = useQuery({
    queryKey: ['access', 'policies'],
    queryFn: fetchAccessPolicies,
  })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const policy = policiesQuery.data?.mcp_policy

  async function updatePolicy(next: AccessPolicyLevel) {
    if (!isAdmin || !policy || next === policy) return
    setSaving(true)
    setError(null)
    try {
      await patchAccessPolicies({ mcp_policy: next })
      await onPolicySaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">Tenant MCP policy</CardTitle>
        <CardDescription>
          Organization-wide ceiling for MCP OAuth grants and tool write access.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 p-6">
        {policiesQuery.error ? (
          <p className="text-sm text-destructive">{queryErrorMessage(policiesQuery.error)}</p>
        ) : null}
        {error ? <p className="text-sm text-destructive">{error}</p> : null}
        {policiesQuery.isLoading ? (
          <p className="text-sm text-muted-foreground">Loading policy…</p>
        ) : policy ? (
          isAdmin ? (
            <PolicyLevelToggle value={policy} onChange={updatePolicy} saving={saving} />
          ) : (
            <PolicyBadge policy={policy} />
          )
        ) : (
          <p className="text-sm text-muted-foreground">Policy unavailable.</p>
        )}
      </CardContent>
    </Card>
  )
}

function TenantApiPolicyCard({
  isAdmin,
  onPolicySaved,
}: {
  isAdmin: boolean
  onPolicySaved: () => Promise<void>
}) {
  const policiesQuery = useQuery({
    queryKey: ['access', 'policies'],
    queryFn: fetchAccessPolicies,
  })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const policy = policiesQuery.data?.api_policy

  async function updatePolicy(next: AccessPolicyLevel) {
    if (!isAdmin || !policy || next === policy) return
    setSaving(true)
    setError(null)
    try {
      await patchAccessPolicies({ api_policy: next })
      await onPolicySaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">Tenant API policy</CardTitle>
        <CardDescription>
          Organization-wide ceiling for REST access via personal API keys.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 p-6">
        {policiesQuery.error ? (
          <p className="text-sm text-destructive">{queryErrorMessage(policiesQuery.error)}</p>
        ) : null}
        {error ? <p className="text-sm text-destructive">{error}</p> : null}
        {policiesQuery.isLoading ? (
          <p className="text-sm text-muted-foreground">Loading policy…</p>
        ) : policy ? (
          isAdmin ? (
            <PolicyLevelToggle value={policy} onChange={updatePolicy} saving={saving} />
          ) : (
            <PolicyBadge policy={policy} />
          )
        ) : (
          <p className="text-sm text-muted-foreground">Policy unavailable.</p>
        )}
      </CardContent>
    </Card>
  )
}

function GrantRowActions({
  grantId,
  isActive,
  onRevoked,
}: {
  grantId: string
  isActive: boolean
  onRevoked: () => Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function revoke() {
    setBusy(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/access/mcp/grants/${grantId}`, { method: 'DELETE' })
      if (!res.ok) throw new Error(await parseApiError(res))
      await onRevoked()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-1">
      <Button type="button" size="sm" variant="outline" disabled={!isActive || busy} onClick={revoke}>
        Revoke
      </Button>
      {error ? <p className="text-xs text-destructive">{error}</p> : null}
    </div>
  )
}

function MyOAuthGrantsCard({ onRevoked }: { onRevoked: () => Promise<void> }) {
  const grantsQuery = useQuery({
    queryKey: ['access', 'mcp-grants', 'mine'],
    queryFn: () => fetchMcpGrants('mine'),
  })
  const grants = grantsQuery.data?.grants ?? []

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">My OAuth grants</CardTitle>
        <CardDescription>MCP clients you have authorized for this tenant.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 p-6">
        {grantsQuery.error ? (
          <p className="text-sm text-destructive">{queryErrorMessage(grantsQuery.error)}</p>
        ) : null}
        {grantsQuery.isLoading ? (
          <p className="text-sm text-muted-foreground">Loading grants…</p>
        ) : grants.length === 0 ? (
          <p className="text-sm text-muted-foreground">No OAuth grants yet.</p>
        ) : (
          <div className="space-y-3">
            {grants.map((grant) => (
              <div
                key={grant.id}
                className="flex flex-col gap-3 rounded-lg border border-border p-4 sm:flex-row sm:items-start sm:justify-between"
              >
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium">{grant.client_name}</span>
                    <ScopeBadge scope={grant.scope} />
                    <StatusBadge active={grant.is_active} />
                  </div>
                  <p className="font-mono text-xs text-muted-foreground">{grant.masked_hint}</p>
                  <p className="text-xs text-muted-foreground">
                    Created {formatDateTime(grant.created_at)}
                    {grant.last_used_at ? ` · Last used ${formatDateTime(grant.last_used_at)}` : ''}
                  </p>
                </div>
                <GrantRowActions grantId={grant.id} isActive={grant.is_active} onRevoked={onRevoked} />
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function OrganizationOAuthGrantsCard({ onRevoked }: { onRevoked: () => Promise<void> }) {
  const grantsQuery = useQuery({
    queryKey: ['access', 'mcp-grants', 'all'],
    queryFn: () => fetchMcpGrants('all'),
    enabled: true,
  })
  const grants = grantsQuery.data?.grants ?? []

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">Organization OAuth grants</CardTitle>
        <CardDescription>Audit and revoke MCP OAuth grants across the tenant.</CardDescription>
      </CardHeader>
      <CardContent className="p-6">
        {grantsQuery.error ? (
          <p className="text-sm text-destructive">{queryErrorMessage(grantsQuery.error)}</p>
        ) : grantsQuery.isLoading ? (
          <p className="text-sm text-muted-foreground">Loading grants…</p>
        ) : grants.length === 0 ? (
          <p className="text-sm text-muted-foreground">No grants in this tenant.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className={tableHeadClass}>
                  <th className="py-2 pr-3 font-medium">User</th>
                  <th className="py-2 pr-3 font-medium">Client</th>
                  <th className="py-2 pr-3 font-medium">Scope</th>
                  <th className="py-2 pr-3 font-medium">Token Hint</th>
                  <th className="py-2 pr-3 font-medium">Status</th>
                  <th className="py-2 font-medium" />
                </tr>
              </thead>
              <tbody>
                {grants.map((grant) => (
                  <tr key={grant.id}>
                    <td className={cn(tableCellClass, 'pr-3 font-mono text-xs')}>{grant.user_id}</td>
                    <td className={cn(tableCellClass, 'pr-3')}>{grant.client_name}</td>
                    <td className={cn(tableCellClass, 'pr-3')}>
                      <ScopeBadge scope={grant.scope} />
                    </td>
                    <td className={cn(tableCellClass, 'pr-3 font-mono text-xs')}>
                      {grant.masked_hint}
                    </td>
                    <td className={cn(tableCellClass, 'pr-3')}>
                      <StatusBadge active={grant.is_active} />
                    </td>
                    <td className={tableCellClass}>
                      <GrantRowActions
                        grantId={grant.id}
                        isActive={grant.is_active}
                        onRevoked={onRevoked}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function ApiKeyRevokeButton({
  keyId,
  isActive,
  onRevoked,
}: {
  keyId: string
  isActive: boolean
  onRevoked: () => Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function revoke() {
    setBusy(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/access/api-keys/${keyId}`, { method: 'DELETE' })
      if (!res.ok) throw new Error(await parseApiError(res))
      await onRevoked()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-1">
      <Button type="button" size="sm" variant="outline" disabled={!isActive || busy} onClick={revoke}>
        Revoke
      </Button>
      {error ? <p className="text-xs text-destructive">{error}</p> : null}
    </div>
  )
}

function PersonalApiKeysCard({ onKeysChanged }: { onKeysChanged: () => Promise<void> }) {
  const keysQuery = useQuery({
    queryKey: ['access', 'api-keys', 'mine'],
    queryFn: () => fetchApiKeys('mine'),
  })
  const apiPolicy = keysQuery.data?.api_policy
  const keys = keysQuery.data?.api_keys ?? []

  const [name, setName] = useState('')
  const [scope, setScope] = useState<TokenScope>('read_only')
  const [expiry, setExpiry] = useState<'never' | '30' | '90' | '365'>('never')
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)
  const [revealedToken, setRevealedToken] = useState<string | null>(null)

  const policyDisabled = apiPolicy === 'disabled'

  async function createKey() {
    if (!name.trim() || policyDisabled) return
    setCreating(true)
    setCreateError(null)
    try {
      const expires_in_days =
        expiry === 'never' ? null : Number.parseInt(expiry, 10)
      const res = await fetch(`${apiBase}/v1/access/api-keys`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: name.trim(),
          scope,
          expires_in_days,
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      const body = (await res.json()) as ApiKey
      if (body.token) setRevealedToken(body.token)
      setName('')
      setScope('read_only')
      setExpiry('never')
      await onKeysChanged()
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : String(err))
    } finally {
      setCreating(false)
    }
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">Personal API keys</CardTitle>
        <CardDescription>
          Issue personal access tokens for scripts and integrations. Keys inherit your RBAC groups
          and respect the tenant API policy ceiling.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-6 p-6">
        {keysQuery.error ? (
          <p className="text-sm text-destructive">{queryErrorMessage(keysQuery.error)}</p>
        ) : null}
        {policyDisabled ? (
          <p className="text-sm text-muted-foreground">
            API keys cannot be created while tenant API access is disabled.
          </p>
        ) : null}

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="space-y-2 sm:col-span-2">
            <Label htmlFor="api-key-name">Name</Label>
            <Input
              id="api-key-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="CI deploy key"
              disabled={policyDisabled}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="api-key-scope">Scope</Label>
            <select
              id="api-key-scope"
              className={selectClassName}
              value={scope}
              disabled={policyDisabled}
              onChange={(e) => setScope(e.target.value as TokenScope)}
            >
              <option value="read_only">{SCOPE_LABEL.read_only}</option>
              <option value="read_write">{SCOPE_LABEL.read_write}</option>
            </select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="api-key-expiry">Expiry</Label>
            <select
              id="api-key-expiry"
              className={selectClassName}
              value={expiry}
              disabled={policyDisabled}
              onChange={(e) => setExpiry(e.target.value as typeof expiry)}
            >
              <option value="never">Never</option>
              <option value="30">30 days</option>
              <option value="90">90 days</option>
              <option value="365">365 days</option>
            </select>
          </div>
        </div>
        {createError ? <p className="text-sm text-destructive">{createError}</p> : null}
        <Button
          type="button"
          disabled={creating || policyDisabled || !name.trim()}
          onClick={createKey}
        >
          {creating ? 'Creating…' : 'Create API Key'}
        </Button>

        {revealedToken ? (
          <div className="space-y-3 rounded-lg border border-border bg-muted p-4">
            <p className="text-sm font-medium">Copy your new API key now</p>
            <p className="text-xs text-muted-foreground">
              This token is shown only once. Store it in a password manager.
            </p>
            <Input readOnly value={revealedToken} className="font-mono text-xs" />
            <div className="flex flex-wrap gap-2">
              <CopyTextButton text={revealedToken} label="Copy Key" />
              <Button type="button" size="sm" variant="outline" onClick={() => setRevealedToken(null)}>
                Dismiss
              </Button>
            </div>
          </div>
        ) : null}

        <Separator />

        {keysQuery.isLoading ? (
          <p className="text-sm text-muted-foreground">Loading keys…</p>
        ) : keys.length === 0 ? (
          <p className="text-sm text-muted-foreground">No API keys yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className={tableHeadClass}>
                  <th className="py-2 pr-3 font-medium">Name</th>
                  <th className="py-2 pr-3 font-medium">Scope</th>
                  <th className="py-2 pr-3 font-medium">Hint</th>
                  <th className="py-2 pr-3 font-medium">Expires</th>
                  <th className="py-2 pr-3 font-medium">Status</th>
                  <th className="py-2 font-medium" />
                </tr>
              </thead>
              <tbody>
                {keys.map((key) => (
                  <tr key={key.id}>
                    <td className={cn(tableCellClass, 'pr-3')}>{key.name}</td>
                    <td className={cn(tableCellClass, 'pr-3')}>
                      <ScopeBadge scope={key.scope} />
                    </td>
                    <td className={cn(tableCellClass, 'pr-3 font-mono text-xs')}>{key.masked_hint}</td>
                    <td className={cn(tableCellClass, 'pr-3')}>{formatDateTime(key.expires_at)}</td>
                    <td className={cn(tableCellClass, 'pr-3')}>
                      <StatusBadge active={key.is_active} />
                    </td>
                    <td className={tableCellClass}>
                      <ApiKeyRevokeButton
                        keyId={key.id}
                        isActive={key.is_active}
                        onRevoked={onKeysChanged}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function OrganizationApiKeysCard({ onRevoked }: { onRevoked: () => Promise<void> }) {
  const keysQuery = useQuery({
    queryKey: ['access', 'api-keys', 'all'],
    queryFn: () => fetchApiKeys('all'),
  })
  const keys = keysQuery.data?.api_keys ?? []

  return (
    <Card>
      <CardHeader className="border-b">
        <CardTitle className="text-base">Organization API keys</CardTitle>
        <CardDescription>Audit personal API keys issued across the tenant.</CardDescription>
      </CardHeader>
      <CardContent className="p-6">
        {keysQuery.error ? (
          <p className="text-sm text-destructive">{queryErrorMessage(keysQuery.error)}</p>
        ) : keysQuery.isLoading ? (
          <p className="text-sm text-muted-foreground">Loading keys…</p>
        ) : keys.length === 0 ? (
          <p className="text-sm text-muted-foreground">No API keys in this tenant.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className={tableHeadClass}>
                  <th className="py-2 pr-3 font-medium">User</th>
                  <th className="py-2 pr-3 font-medium">Name</th>
                  <th className="py-2 pr-3 font-medium">Scope</th>
                  <th className="py-2 pr-3 font-medium">Hint</th>
                  <th className="py-2 pr-3 font-medium">Status</th>
                  <th className="py-2 font-medium" />
                </tr>
              </thead>
              <tbody>
                {keys.map((key) => (
                  <tr key={key.id}>
                    <td className={cn(tableCellClass, 'pr-3 font-mono text-xs')}>{key.user_id}</td>
                    <td className={cn(tableCellClass, 'pr-3')}>{key.name}</td>
                    <td className={cn(tableCellClass, 'pr-3')}>
                      <ScopeBadge scope={key.scope} />
                    </td>
                    <td className={cn(tableCellClass, 'pr-3 font-mono text-xs')}>{key.masked_hint}</td>
                    <td className={cn(tableCellClass, 'pr-3')}>
                      <StatusBadge active={key.is_active} />
                    </td>
                    <td className={tableCellClass}>
                      <ApiKeyRevokeButton
                        keyId={key.id}
                        isActive={key.is_active}
                        onRevoked={onRevoked}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function OpenApiExplorerCard() {
  const specQuery = useQuery({
    queryKey: ['openapi', 'spec'],
    queryFn: fetchOpenApiSpec,
  })
  const [filter, setFilter] = useState('')
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [tryResults, setTryResults] = useState<Record<string, TryResult>>({})
  const [tryBusy, setTryBusy] = useState<Record<string, boolean>>({})

  const endpoints = useMemo(() => {
    if (!specQuery.data) return []
    return flattenOpenApiPaths(specQuery.data)
  }, [specQuery.data])

  const filtered = useMemo(() => {
    const q = filter.trim().toLowerCase()
    if (!q) return endpoints
    return endpoints.filter((entry) => {
      const { path, method, operation } = entry
      const tagText = (operation.tags ?? []).join(' ')
      const haystack = [path, method, operation.summary, operation.description, tagText]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return haystack.includes(q)
    })
  }, [endpoints, filter])

  function toggleExpanded(key: string) {
    setExpanded((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  async function tryEndpoint(path: string, method: string) {
    const key = endpointKey(path, method)
    setTryBusy((prev) => ({ ...prev, [key]: true }))
    try {
      const res = await fetch(`${apiBase}${path}`)
      const text = await res.text()
      let formatted = text
      try {
        formatted = JSON.stringify(JSON.parse(text), null, 2)
      } catch {
        // keep raw text
      }
      setTryResults((prev) => ({
        ...prev,
        [key]: { status: res.status, body: formatted },
      }))
    } catch (err) {
      setTryResults((prev) => ({
        ...prev,
        [key]: {
          status: 0,
          body: err instanceof Error ? err.message : String(err),
        },
      }))
    } finally {
      setTryBusy((prev) => ({ ...prev, [key]: false }))
    }
  }

  return (
    <Card>
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle className="text-base">Interactive OpenAPI explorer</CardTitle>
            <CardDescription>
              Browse generated routes from the FastAPI service. Try safe parameterless GET routes
              in-browser.
            </CardDescription>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="button" size="sm" variant="outline" asChild>
              <a href={`${apiBase}/docs`} target="_blank" rel="noreferrer">
                <ExternalLinkIcon className="size-4" />
                Open Swagger UI
              </a>
            </Button>
            <Button type="button" size="sm" variant="outline" asChild>
              <a href={`${apiBase}/openapi.json`} target="_blank" rel="noreferrer">
                <ExternalLinkIcon className="size-4" />
                OpenAPI JSON
              </a>
            </Button>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4 p-6">
        {specQuery.error ? (
          <p className="text-sm text-destructive">{queryErrorMessage(specQuery.error)}</p>
        ) : null}
        <Input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter by path, method, summary, or tag"
        />
        {specQuery.isLoading ? (
          <p className="text-sm text-muted-foreground">Loading OpenAPI spec…</p>
        ) : filtered.length === 0 ? (
          <p className="text-sm text-muted-foreground">No matching endpoints.</p>
        ) : (
          <div className="space-y-2">
            {filtered.map((entry) => {
              const key = endpointKey(entry.path, entry.method)
              const isOpen = Boolean(expanded[key])
              const tryResult = tryResults[key]
              const busy = Boolean(tryBusy[key])
              const previewPayload = {
                parameters: entry.operation.parameters ?? null,
                requestBody: entry.operation.requestBody ?? null,
              }
              const showTry = canTryGet(entry.path, entry.method)

              return (
                <div key={key} className="rounded-lg border border-border">
                  <button
                    type="button"
                    className="flex w-full items-start gap-3 p-3 text-left hover:bg-muted/50"
                    onClick={() => toggleExpanded(key)}
                  >
                    {isOpen ? (
                      <ChevronDownIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                    ) : (
                      <ChevronRightIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                    )}
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant="outline">{entry.method}</Badge>
                        <span className="font-mono text-xs">{entry.path}</span>
                      </div>
                      {entry.operation.summary ? (
                        <p className="text-sm text-muted-foreground">{entry.operation.summary}</p>
                      ) : null}
                    </div>
                  </button>
                  {isOpen ? (
                    <div className="space-y-3 border-t border-border p-3">
                      {entry.operation.description ? (
                        <p className="text-sm text-muted-foreground">{entry.operation.description}</p>
                      ) : null}
                      {(previewPayload.parameters || previewPayload.requestBody) && (
                        <pre className="max-h-60 overflow-auto rounded-md bg-muted p-3 font-mono text-xs">
                          {JSON.stringify(previewPayload, null, 2)}
                        </pre>
                      )}
                      {showTry ? (
                        <Button
                          type="button"
                          size="sm"
                          variant="secondary"
                          disabled={busy}
                          onClick={() => tryEndpoint(entry.path, entry.method)}
                        >
                          {busy ? 'Trying…' : 'Try it'}
                        </Button>
                      ) : null}
                      {tryResult ? (
                        <div className="space-y-1">
                          <p className="text-xs text-muted-foreground">
                            HTTP {tryResult.status || 'error'}
                          </p>
                          <pre className="max-h-60 overflow-auto rounded-md bg-muted p-3 font-mono text-xs">
                            {tryResult.body}
                          </pre>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              )
            })}
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function MembershipBadges({
  memberships,
}: {
  memberships: Array<{ id: string; slug: string; name: string }>
}) {
  if (memberships.length === 0) {
    return <p className="text-sm text-muted-foreground">No group memberships.</p>
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-xs text-muted-foreground">Groups:</span>
      {memberships.map((g) => (
        <Badge key={g.id} variant="outline">
          {g.name}
        </Badge>
      ))}
    </div>
  )
}

function InvitationStatusBadge({ status }: { status: string }) {
  const variant =
    status === 'pending' ? 'secondary' : status === 'accepted' ? 'outline' : 'outline'
  return <Badge variant={variant}>{status}</Badge>
}

function SsoStatusBadge({ status, connectionId }: { status: string; connectionId: string }) {
  const variant =
    status === 'active' ? 'secondary' : status === 'pending_setup' ? 'outline' : 'outline'
  return (
    <Badge variant={variant} data-testid={`sso-status-${connectionId}`}>
      {status}
    </Badge>
  )
}

function TeamMembersCard({ groups }: { groups: RbacGroup[] }) {
  const queryClient = useQueryClient()
  const [inviteOpen, setInviteOpen] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [removeBusy, setRemoveBusy] = useState<string | null>(null)
  const [revokeBusy, setRevokeBusy] = useState<string | null>(null)

  const usersQuery = useQuery({
    queryKey: ['rbac', 'users'],
    queryFn: fetchRbacUsers,
  })
  const invitationsQuery = useQuery({
    queryKey: ['rbac', 'invitations'],
    queryFn: fetchRbacInvitations,
  })

  const users = usersQuery.data ?? []
  const invitations = invitationsQuery.data ?? []

  async function invalidateTeamQueries() {
    await queryClient.invalidateQueries({ queryKey: ['rbac', 'users'] })
    await queryClient.invalidateQueries({ queryKey: ['rbac', 'groups'] })
    await queryClient.invalidateQueries({ queryKey: ['rbac', 'me'] })
  }

  async function removeUser(userId: string) {
    setRemoveBusy(userId)
    setActionError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/users/${encodeURIComponent(userId)}`, {
        method: 'DELETE',
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await invalidateTeamQueries()
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setRemoveBusy(null)
    }
  }

  async function revokeInvitation(invitationId: string) {
    setRevokeBusy(invitationId)
    setActionError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/invitations/${invitationId}`, {
        method: 'DELETE',
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['rbac', 'invitations'] })
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setRevokeBusy(null)
    }
  }

  return (
    <>
      <Card data-testid="team-members-card">
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="text-base">Team members &amp; invitations</CardTitle>
              <CardDescription>
                Invite teammates, manage pending invitations, and remove users from the tenant.
              </CardDescription>
            </div>
            <Button
              type="button"
              size="sm"
              data-testid="invite-member-button"
              onClick={() => setInviteOpen(true)}
            >
              <PlusIcon className="size-4" />
              Invite Member
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-6 p-6">
          {usersQuery.error ? (
            <p className="text-sm text-destructive">{queryErrorMessage(usersQuery.error)}</p>
          ) : null}
          {invitationsQuery.error ? (
            <p className="text-sm text-destructive">{queryErrorMessage(invitationsQuery.error)}</p>
          ) : null}
          {actionError ? (
            <p className="text-sm text-destructive" data-testid="team-members-error">
              {actionError}
            </p>
          ) : null}

          <div className="space-y-3">
            <h3 className="text-sm font-medium">Active members</h3>
            {usersQuery.isLoading ? (
              <p className="text-sm text-muted-foreground">Loading members…</p>
            ) : users.length === 0 ? (
              <p className="text-sm text-muted-foreground">No members in this tenant.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className={tableHeadClass}>
                      <th className="py-2 pr-3 font-medium">Email / Display Name</th>
                      <th className="py-2 pr-3 font-medium">User ID</th>
                      <th className="py-2 pr-3 font-medium">Groups</th>
                      <th className="py-2 pr-3 font-medium">Status</th>
                      <th className="py-2 font-medium" />
                    </tr>
                  </thead>
                  <tbody>
                    {users.map((u) => (
                      <tr key={u.user_id}>
                        <td className={cn(tableCellClass, 'pr-3')}>
                          <div>
                            {u.email ?? '—'}
                            {u.display_name ? (
                              <span className="block text-xs text-muted-foreground">
                                {u.display_name}
                              </span>
                            ) : null}
                          </div>
                        </td>
                        <td className={cn(tableCellClass, 'pr-3 font-mono text-xs')}>{u.user_id}</td>
                        <td className={cn(tableCellClass, 'pr-3')}>
                          <div className="flex flex-wrap gap-1">
                            {u.groups.map((g) => (
                              <Badge key={g.id} variant="outline">
                                {g.name}
                              </Badge>
                            ))}
                          </div>
                        </td>
                        <td className={cn(tableCellClass, 'pr-3')}>
                          {u.status ? <Badge variant="outline">{u.status}</Badge> : '—'}
                        </td>
                        <td className={tableCellClass}>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            data-testid={`remove-user-${u.user_id}`}
                            disabled={removeBusy === u.user_id}
                            onClick={() => removeUser(u.user_id)}
                          >
                            {removeBusy === u.user_id ? 'Removing…' : 'Remove'}
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <Separator />

          <div className="space-y-3">
            <h3 className="text-sm font-medium">Invitations</h3>
            {invitationsQuery.isLoading ? (
              <p className="text-sm text-muted-foreground">Loading invitations…</p>
            ) : invitations.length === 0 ? (
              <p className="text-sm text-muted-foreground">No invitations.</p>
            ) : (
              <div className="space-y-3">
                {invitations.map((inv) => {
                  const targetGroups = inv.group_names ?? inv.group_slugs ?? inv.group_ids
                  return (
                    <div
                      key={inv.id}
                      data-testid={`invitation-row-${inv.email}`}
                      className="flex flex-col gap-3 rounded-lg border border-border p-4 sm:flex-row sm:items-start sm:justify-between"
                    >
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-medium">{inv.email}</span>
                          <InvitationStatusBadge status={inv.status} />
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs text-muted-foreground">Target groups:</span>
                          {targetGroups.map((label) => (
                            <Badge key={label} variant="outline">
                              {label}
                            </Badge>
                          ))}
                        </div>
                        {inv.invite_url ? (
                          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                            <span
                              className="break-all font-mono text-xs text-muted-foreground"
                              data-testid={`invite-url-${inv.id}`}
                            >
                              {inv.invite_url}
                            </span>
                            <CopyTextButton text={inv.invite_url} label="Copy Invite URL" />
                          </div>
                        ) : null}
                      </div>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        data-testid={`revoke-invitation-${inv.id}`}
                        disabled={inv.status !== 'pending' || revokeBusy === inv.id}
                        onClick={() => revokeInvitation(inv.id)}
                      >
                        {revokeBusy === inv.id ? 'Revoking…' : 'Revoke'}
                      </Button>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      <InviteMemberDialog
        open={inviteOpen}
        onOpenChange={setInviteOpen}
        groups={groups}
      />
    </>
  )
}

function InviteMemberDialog({
  open,
  onOpenChange,
  groups,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  groups: RbacGroup[]
}) {
  const queryClient = useQueryClient()
  const [email, setEmail] = useState('')
  const [selectedGroupIds, setSelectedGroupIds] = useState<string[]>([])
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function reset() {
    setEmail('')
    setSelectedGroupIds([])
    setError(null)
  }

  function toggleGroup(groupId: string, checked: boolean) {
    setSelectedGroupIds((prev) =>
      checked ? [...prev, groupId] : prev.filter((id) => id !== groupId),
    )
  }

  async function submit() {
    if (!email.trim()) {
      setError('Email is required.')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/invitations`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email: email.trim(),
          group_ids: selectedGroupIds,
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['rbac', 'invitations'] })
      onOpenChange(false)
      reset()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next)
        if (!next) reset()
      }}
    >
      <DialogContent className="max-h-screen overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Invite member</DialogTitle>
          <DialogDescription>
            Send an Auth0 Organization invitation and assign initial RBAC groups.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <div className="space-y-2">
            <Label htmlFor="invite-email">Email</Label>
            <Input
              id="invite-email"
              data-testid="invite-email-input"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="teammate@company.com"
            />
          </div>
          <div className="space-y-2">
            <p className="text-sm font-medium">Groups</p>
            {groups.length === 0 ? (
              <p className="text-sm text-muted-foreground">No groups available.</p>
            ) : (
              <div className="flex flex-col gap-2">
                {groups.map((g) => (
                  <label
                    key={g.id}
                    className="flex cursor-pointer items-center gap-2 text-sm"
                  >
                    <input
                      type="checkbox"
                      className="size-4 rounded border border-input"
                      data-testid={`invite-group-${g.slug}`}
                      checked={selectedGroupIds.includes(g.id)}
                      onChange={(e) => toggleGroup(g.id, e.target.checked)}
                    />
                    {g.name}
                  </label>
                ))}
              </div>
            )}
          </div>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            data-testid="submit-invite-button"
            disabled={submitting || !email.trim()}
            onClick={submit}
          >
            {submitting ? 'Sending…' : 'Send invitation'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function EnterpriseSsoCard() {
  const queryClient = useQueryClient()
  const [addOpen, setAddOpen] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [toggleBusy, setToggleBusy] = useState<string | null>(null)
  const [deleteBusy, setDeleteBusy] = useState<string | null>(null)

  const connectionsQuery = useQuery({
    queryKey: ['rbac', 'sso-connections'],
    queryFn: fetchSsoConnections,
  })
  const connections = connectionsQuery.data ?? []

  async function toggleConnection(conn: SsoConnection) {
    setToggleBusy(conn.id)
    setActionError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/sso-connections/${conn.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          status: conn.status === 'active' ? 'disabled' : 'active',
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['rbac', 'sso-connections'] })
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setToggleBusy(null)
    }
  }

  async function deleteConnection(connectionId: string) {
    setDeleteBusy(connectionId)
    setActionError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/sso-connections/${connectionId}`, {
        method: 'DELETE',
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['rbac', 'sso-connections'] })
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err))
    } finally {
      setDeleteBusy(null)
    }
  }

  return (
    <>
      <Card data-testid="enterprise-sso-card">
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="text-base">Enterprise SSO connections</CardTitle>
              <CardDescription>
                Configure Auth0 Enterprise connections and self-service setup links for your IdP.
              </CardDescription>
            </div>
            <Button
              type="button"
              size="sm"
              data-testid="add-sso-connection-button"
              onClick={() => setAddOpen(true)}
            >
              <PlusIcon className="size-4" />
              Add SSO Connection
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4 p-6">
          {connectionsQuery.error ? (
            <p className="text-sm text-destructive">{queryErrorMessage(connectionsQuery.error)}</p>
          ) : null}
          {actionError ? <p className="text-sm text-destructive">{actionError}</p> : null}
          {connectionsQuery.isLoading ? (
            <p className="text-sm text-muted-foreground">Loading connections…</p>
          ) : connections.length === 0 ? (
            <p className="text-sm text-muted-foreground">No SSO connections yet.</p>
          ) : (
            <div className="space-y-3">
              {connections.map((conn) => {
                const strategyLabel =
                  SSO_STRATEGY_LABEL[conn.strategy as SsoStrategy] ?? conn.strategy
                const isActive = conn.status === 'active'
                return (
                  <div
                    key={conn.id}
                    className="space-y-3 rounded-lg border border-border p-4"
                  >
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-medium">{conn.display_name}</span>
                          <Badge variant="outline">{strategyLabel}</Badge>
                          <SsoStatusBadge status={conn.status} connectionId={conn.id} />
                        </div>
                        <div className="flex flex-wrap gap-1">
                          {conn.domains.map((domain) => (
                            <Badge key={domain} variant="secondary">
                              {domain}
                            </Badge>
                          ))}
                        </div>
                        {conn.ticket_url ? (
                          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                            <span
                              className="break-all font-mono text-xs text-muted-foreground"
                              data-testid={`sso-ticket-url-${conn.id}`}
                            >
                              {conn.ticket_url}
                            </span>
                            <CopyTextButton text={conn.ticket_url} label="Copy Setup Link" />
                          </div>
                        ) : null}
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          data-testid={`toggle-sso-${conn.id}`}
                          disabled={toggleBusy === conn.id}
                          onClick={() => toggleConnection(conn)}
                        >
                          {toggleBusy === conn.id
                            ? 'Updating…'
                            : isActive
                              ? 'Disable'
                              : 'Enable'}
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={deleteBusy === conn.id}
                          data-testid={`delete-sso-${conn.id}`}
                          onClick={() => deleteConnection(conn.id)}
                        >
                          {deleteBusy === conn.id ? 'Deleting…' : 'Delete'}
                        </Button>
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </CardContent>
      </Card>

      <AddSsoConnectionDialog open={addOpen} onOpenChange={setAddOpen} />
    </>
  )
}

function AddSsoConnectionDialog({
  open,
  onOpenChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const queryClient = useQueryClient()
  const [displayName, setDisplayName] = useState('')
  const [name, setName] = useState('')
  const [nameTouched, setNameTouched] = useState(false)
  const [strategy, setStrategy] = useState<SsoStrategy>('samlp')
  const [domains, setDomains] = useState('')
  const [showAsButton, setShowAsButton] = useState(true)
  const [assignMembershipOnLogin, setAssignMembershipOnLogin] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function reset() {
    setDisplayName('')
    setName('')
    setNameTouched(false)
    setStrategy('samlp')
    setDomains('')
    setShowAsButton(true)
    setAssignMembershipOnLogin(true)
    setError(null)
  }

  function onDisplayNameChange(value: string) {
    setDisplayName(value)
    if (!nameTouched) setName(slugify(value))
  }

  async function submit() {
    if (!displayName.trim()) {
      setError('Display name is required.')
      return
    }
    const finalName = (nameTouched ? name : slugify(displayName)).trim()
    if (!finalName) {
      setError('Connection name is required.')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/sso-connections`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          display_name: displayName.trim(),
          name: finalName,
          strategy,
          domains: domains
            .split(',')
            .map((d) => d.trim())
            .filter(Boolean),
          show_as_button: showAsButton,
          assign_membership_on_login: assignMembershipOnLogin,
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      await queryClient.invalidateQueries({ queryKey: ['rbac', 'sso-connections'] })
      onOpenChange(false)
      reset()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next)
        if (!next) reset()
      }}
    >
      <DialogContent className="max-h-screen overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Add SSO connection</DialogTitle>
          <DialogDescription>
            Create an Auth0 Enterprise connection with a self-service setup ticket for your IdP
            administrator.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <div className="space-y-2">
            <Label htmlFor="sso-display-name">Display name</Label>
            <Input
              id="sso-display-name"
              data-testid="sso-display-name-input"
              value={displayName}
              onChange={(e) => onDisplayNameChange(e.target.value)}
              placeholder="Acme Okta SAML"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="sso-name">Connection name</Label>
            <Input
              id="sso-name"
              data-testid="sso-name-input"
              value={name}
              onChange={(e) => {
                setNameTouched(true)
                setName(e.target.value)
              }}
              className="font-mono text-xs"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="sso-strategy">Strategy</Label>
            <select
              id="sso-strategy"
              data-testid="sso-strategy-select"
              className={selectClassName}
              value={strategy}
              onChange={(e) => setStrategy(e.target.value as SsoStrategy)}
            >
              <option value="samlp">SAML</option>
              <option value="oidc">OIDC</option>
              <option value="okta">Okta</option>
              <option value="waad">Microsoft Entra ID</option>
              <option value="google-apps">Google Workspace</option>
            </select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="sso-domains">Email domains</Label>
            <Input
              id="sso-domains"
              data-testid="sso-domains-input"
              value={domains}
              onChange={(e) => setDomains(e.target.value)}
              placeholder="acme.example, acme.io"
            />
          </div>
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="size-4 rounded border border-input"
              checked={showAsButton}
              onChange={(e) => setShowAsButton(e.target.checked)}
            />
            Show as login button on sign-in
          </label>
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input
              type="checkbox"
              className="size-4 rounded border border-input"
              checked={assignMembershipOnLogin}
              onChange={(e) => setAssignMembershipOnLogin(e.target.checked)}
            />
            Assign organization membership on login
          </label>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            data-testid="submit-sso-connection-button"
            disabled={submitting || !displayName.trim()}
            onClick={submit}
          >
            {submitting ? 'Creating…' : 'Add connection'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function GroupCard({
  group,
  onSaved,
  onDeleted,
}: {
  group: RbacGroup
  onSaved: () => Promise<void>
  onDeleted: () => Promise<void>
}) {
  const [draft, setDraft] = useState<GroupDraft>(() => draftFromGroup(group))
  const [memberInput, setMemberInput] = useState('')
  const [saving, setSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)

  function patchDraft(partial: Partial<GroupDraft>) {
    setDraft((prev) => ({ ...prev, ...partial }))
    setDirty(true)
  }

  function addMember() {
    const id = memberInput.trim()
    if (!id) return
    if (draft.member_user_ids.includes(id)) {
      setMemberInput('')
      return
    }
    patchDraft({ member_user_ids: [...draft.member_user_ids, id] })
    setMemberInput('')
  }

  function removeMember(userId: string) {
    patchDraft({
      member_user_ids: draft.member_user_ids.filter((m) => m !== userId),
    })
  }

  async function save() {
    setSaving(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/groups/${group.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: draft.name.trim(),
          description: draft.description.trim(),
          idp_group_name: draft.idp_group_name.trim() || null,
          is_tenant_admin: draft.is_tenant_admin,
          can_manage_secrets: draft.can_manage_secrets || draft.is_tenant_admin,
          members: draft.member_user_ids,
          swimlane_permissions: draft.swimlane_permissions,
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      setDirty(false)
      await onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  async function removeGroup() {
    setDeleting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/groups/${group.id}`, { method: 'DELETE' })
      if (!res.ok) throw new Error(await parseApiError(res))
      await onDeleted()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setDeleting(false)
    }
  }

  const isAdminsGroup = group.slug === 'admins'

  return (
    <Card data-testid={`rbac-group-card-${group.slug}`}>
      <CardHeader className="border-b">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle className="text-base">{group.name}</CardTitle>
            <CardDescription className="font-mono text-xs">{group.slug}</CardDescription>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="button" size="sm" onClick={save} disabled={saving || !dirty}>
              {saving ? 'Saving…' : 'Save Changes'}
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={isAdminsGroup || deleting}
              onClick={removeGroup}
            >
              <Trash2Icon className="size-4" />
              Delete Group
            </Button>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-6 p-6">
        {error ? <p className="text-sm text-destructive">{error}</p> : null}
        {isAdminsGroup ? (
          <p className="text-sm text-muted-foreground">The built-in admins group cannot be deleted.</p>
        ) : null}

        <div className="space-y-2">
          <Label htmlFor={`group-name-${group.id}`}>Name</Label>
          <Input
            id={`group-name-${group.id}`}
            value={draft.name}
            onChange={(e) => patchDraft({ name: e.target.value })}
          />
        </div>

        <div className="space-y-2">
          <Label htmlFor={`group-desc-${group.id}`}>Description</Label>
          <Input
            id={`group-desc-${group.id}`}
            value={draft.description}
            onChange={(e) => patchDraft({ description: e.target.value })}
            placeholder="Who this group is for"
          />
        </div>

        <div className="space-y-2">
          <Label htmlFor={`group-idp-${group.id}`}>IdP Group Claim</Label>
          <Input
            id={`group-idp-${group.id}`}
            data-testid={`group-idp-name-${group.slug}`}
            value={draft.idp_group_name}
            onChange={(e) => patchDraft({ idp_group_name: e.target.value })}
            placeholder="e.g. okta-sales"
          />
        </div>

        <CapabilityToggles
          draft={draft}
          onChange={(is_tenant_admin, can_manage_secrets) =>
            patchDraft({
              is_tenant_admin,
              can_manage_secrets: is_tenant_admin ? true : can_manage_secrets,
            })
          }
        />

        <Separator />

        <MembersEditor
          members={draft.member_user_ids}
          memberInput={memberInput}
          onMemberInputChange={setMemberInput}
          onAdd={addMember}
          onRemove={removeMember}
          groupId={group.id}
        />

        <Separator />

        <SwimlaneMatrix
          permissions={draft.swimlane_permissions}
          onChange={(department, level) =>
            patchDraft({
              swimlane_permissions: { ...draft.swimlane_permissions, [department]: level },
            })
          }
        />
      </CardContent>
    </Card>
  )
}

function CapabilityToggles({
  draft,
  onChange,
}: {
  draft: GroupDraft
  onChange: (isTenantAdmin: boolean, canManageSecrets: boolean) => void
}) {
  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:gap-8">
      <label className="flex cursor-pointer items-center gap-2 text-sm">
        <input
          type="checkbox"
          className="size-4 rounded border border-input"
          checked={draft.is_tenant_admin}
          onChange={(e) => onChange(e.target.checked, draft.can_manage_secrets)}
        />
        Tenant admin
      </label>
      <label
        className={cn(
          'flex items-center gap-2 text-sm',
          draft.is_tenant_admin ? 'cursor-not-allowed opacity-60' : 'cursor-pointer',
        )}
      >
        <input
          type="checkbox"
          className="size-4 rounded border border-input"
          checked={draft.can_manage_secrets || draft.is_tenant_admin}
          disabled={draft.is_tenant_admin}
          onChange={(e) => onChange(draft.is_tenant_admin, e.target.checked)}
        />
        Can manage secrets
      </label>
    </div>
  )
}

function MembersEditor({
  members,
  memberInput,
  onMemberInputChange,
  onAdd,
  onRemove,
  groupId,
}: {
  members: string[]
  memberInput: string
  onMemberInputChange: (value: string) => void
  onAdd: () => void
  onRemove: (userId: string) => void
  groupId: string
}) {
  return (
    <div className="space-y-3">
      <div>
        <h3 className="text-sm font-medium">Members</h3>
        <p className="text-xs text-muted-foreground">Auth0 user ids assigned to this group.</p>
      </div>
      <div className="flex flex-wrap gap-2">
        {members.length === 0 ? (
          <span className="text-sm text-muted-foreground">No members</span>
        ) : (
          members.map((userId) => (
            <Badge key={userId} variant="secondary" className="gap-1 pr-1">
              <span className="font-mono text-xs">{userId}</span>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="size-6 p-0"
                aria-label={`Remove ${userId}`}
                onClick={() => onRemove(userId)}
              >
                <XIcon className="size-3" />
              </Button>
            </Badge>
          ))
        )}
      </div>
      <div className="flex flex-col gap-2 sm:flex-row">
        <Input
          id={`member-add-${groupId}`}
          value={memberInput}
          onChange={(e) => onMemberInputChange(e.target.value)}
          placeholder="auth0|user id"
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault()
              onAdd()
            }
          }}
        />
        <Button type="button" variant="outline" onClick={onAdd}>
          Add member
        </Button>
      </div>
    </div>
  )
}

function SwimlaneMatrix({
  permissions,
  onChange,
}: {
  permissions: Record<Department, PermissionLevel>
  onChange: (department: Department, level: PermissionLevel) => void
}) {
  return (
    <div className="space-y-3">
      <div>
        <h3 className="text-sm font-medium">Department swimlanes</h3>
        <p className="text-xs text-muted-foreground">
          Default permission per department; node-level overrides take precedence.
        </p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className={tableHeadClass}>
              <th className="py-2 pr-4 font-medium">Department</th>
              <th className="py-2 font-medium">Permission</th>
            </tr>
          </thead>
          <tbody>
            {DEPARTMENTS.map((dept) => (
              <tr key={dept}>
                <td className={cn(tableCellClass, 'pr-4')}>{DEPARTMENT_LABEL[dept]}</td>
                <td className={tableCellClass}>
                  <select
                    aria-label={`${DEPARTMENT_LABEL[dept]} permission`}
                    value={permissions[dept]}
                    onChange={(e) => onChange(dept, e.target.value as PermissionLevel)}
                    className={cn(selectClassName, 'max-w-xs')}
                  >
                    {PERMISSION_LEVELS.map((level) => (
                      <option key={level} value={level}>
                        {PERMISSION_LABEL[level]}
                      </option>
                    ))}
                  </select>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function NewGroupDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCreated: () => Promise<void>
}) {
  const [name, setName] = useState('')
  const [slug, setSlug] = useState('')
  const [slugTouched, setSlugTouched] = useState(false)
  const [description, setDescription] = useState('')
  const [idpGroupName, setIdpGroupName] = useState('')
  const [isTenantAdmin, setIsTenantAdmin] = useState(false)
  const [canManageSecrets, setCanManageSecrets] = useState(false)
  const [memberInput, setMemberInput] = useState('')
  const [members, setMembers] = useState<string[]>([])
  const [swimlane, setSwimlane] = useState<Record<Department, PermissionLevel>>(() =>
    defaultSwimlanePermissions(),
  )
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function reset() {
    setName('')
    setSlug('')
    setSlugTouched(false)
    setDescription('')
    setIdpGroupName('')
    setIsTenantAdmin(false)
    setCanManageSecrets(false)
    setMemberInput('')
    setMembers([])
    setSwimlane(defaultSwimlanePermissions())
    setError(null)
  }

  function onNameChange(value: string) {
    setName(value)
    if (!slugTouched) setSlug(slugify(value))
  }

  function addMember() {
    const id = memberInput.trim()
    if (!id || members.includes(id)) {
      setMemberInput('')
      return
    }
    setMembers((prev) => [...prev, id])
    setMemberInput('')
  }

  async function submit() {
    if (!name.trim()) {
      setError('Name is required.')
      return
    }
    const finalSlug = (slugTouched ? slug : slugify(name)).trim()
    if (!finalSlug) {
      setError('Slug is required.')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/rbac/groups`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: name.trim(),
          slug: finalSlug,
          description: description.trim(),
          idp_group_name: idpGroupName.trim() || null,
          is_tenant_admin: isTenantAdmin,
          can_manage_secrets: canManageSecrets || isTenantAdmin,
          members,
          swimlane_permissions: swimlane,
        }),
      })
      if (!res.ok) throw new Error(await parseApiError(res))
      onOpenChange(false)
      reset()
      await onCreated()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next)
        if (!next) reset()
      }}
    >
      <DialogContent className="max-h-screen overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>New group</DialogTitle>
          <DialogDescription>
            Create an RBAC group with capability flags, members, and swimlane defaults.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <div className="space-y-2">
            <Label htmlFor="new-group-name">Name</Label>
            <Input
              id="new-group-name"
              value={name}
              onChange={(e) => onNameChange(e.target.value)}
              placeholder="Sales analysts"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="new-group-slug">Slug</Label>
            <Input
              id="new-group-slug"
              value={slug}
              onChange={(e) => {
                setSlugTouched(true)
                setSlug(e.target.value)
              }}
              placeholder="sales-analysts"
              className="font-mono text-xs"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="new-group-desc">Description</Label>
            <Input
              id="new-group-desc"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="new-group-idp">IdP Group Claim</Label>
            <Input
              id="new-group-idp"
              data-testid="new-group-idp-name-input"
              value={idpGroupName}
              onChange={(e) => setIdpGroupName(e.target.value)}
              placeholder="e.g. okta-sales"
            />
          </div>
          <div className="flex flex-col gap-3">
            <label className="flex cursor-pointer items-center gap-2 text-sm">
              <input
                type="checkbox"
                className="size-4 rounded border border-input"
                checked={isTenantAdmin}
                onChange={(e) => setIsTenantAdmin(e.target.checked)}
              />
              Tenant admin
            </label>
            <label
              className={cn(
                'flex items-center gap-2 text-sm',
                isTenantAdmin ? 'cursor-not-allowed opacity-60' : 'cursor-pointer',
              )}
            >
              <input
                type="checkbox"
                className="size-4 rounded border border-input"
                checked={canManageSecrets || isTenantAdmin}
                disabled={isTenantAdmin}
                onChange={(e) => setCanManageSecrets(e.target.checked)}
              />
              Can manage secrets
            </label>
          </div>
          <MembersEditor
            members={members}
            memberInput={memberInput}
            onMemberInputChange={setMemberInput}
            onAdd={addMember}
            onRemove={(id) => setMembers((prev) => prev.filter((m) => m !== id))}
            groupId="new"
          />
          <SwimlaneMatrix
            permissions={swimlane}
            onChange={(department, level) =>
              setSwimlane((prev) => ({ ...prev, [department]: level }))
            }
          />
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="button" onClick={submit} disabled={submitting}>
            {submitting ? 'Creating…' : 'Create group'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}