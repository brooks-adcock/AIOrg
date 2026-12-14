import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { PlusIcon, Trash2Icon, XIcon } from 'lucide-react'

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
import { cn } from '@/lib/utils'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

const DEPARTMENTS = ['sales', 'marketing', 'cx', 'product', 'engineering', 'operations'] as const
const PERMISSION_LEVELS = ['minimum', 'view', 'edit', 'admin'] as const

type Department = (typeof DEPARTMENTS)[number]
type PermissionLevel = (typeof PERMISSION_LEVELS)[number]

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

const selectClassName =
  'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50'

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
  is_tenant_admin: boolean
  can_manage_secrets: boolean
  members: string[]
  swimlane_permissions: Record<string, string>
}

type GroupDraft = {
  name: string
  description: string
  is_tenant_admin: boolean
  can_manage_secrets: boolean
  member_user_ids: string[]
  swimlane_permissions: Record<Department, PermissionLevel>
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

export function UsersAccessView() {
  const queryClient = useQueryClient()
  const [createOpen, setCreateOpen] = useState(false)

  const meQuery = useQuery({ queryKey: ['rbac', 'me'], queryFn: fetchRbacMe })
  const groupsQuery = useQuery({ queryKey: ['rbac', 'groups'], queryFn: fetchRbacGroups })

  const me = meQuery.data
  const groups = groupsQuery.data ?? []

  const identityId = me?.user_id ?? me?.actor_id ?? '—'
  const identityEmail = me?.email

  async function refreshGroups() {
    await queryClient.invalidateQueries({ queryKey: ['rbac', 'groups'] })
    await queryClient.invalidateQueries({ queryKey: ['rbac', 'me'] })
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ScrollArea className="h-full">
        <div className="space-y-6 p-6">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="space-y-1">
              <h1 className="text-lg font-semibold">Users &amp; Access</h1>
              <p className="max-w-lg text-sm text-muted-foreground">
                Auth0 Organizations defines the SSO boundary for sign-in. AIOrg RBAC groups, member
                IDs, and department swimlane defaults live here — per-node overrides win over
                swimlane permissions when both apply.
              </p>
            </div>
            <Button type="button" onClick={() => setCreateOpen(true)}>
              <PlusIcon className="size-4" />
              New Group
            </Button>
          </div>

          {meQuery.error ? (
            <p className="text-sm text-destructive">{queryErrorMessage(meQuery.error)}</p>
          ) : null}
          {groupsQuery.error ? (
            <p className="text-sm text-destructive">{queryErrorMessage(groupsQuery.error)}</p>
          ) : null}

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
                    {me.can_manage_secrets ? (
                      <Badge variant="outline">Secrets Manager</Badge>
                    ) : null}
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
                    key={`${group.id}:${group.name}:${group.member_user_ids.join(',')}:${JSON.stringify(group.swimlane_permissions)}`}
                    group={group}
                    onSaved={refreshGroups}
                    onDeleted={refreshGroups}
                  />
                ))}
              </div>
            )}
          </div>
        </div>
      </ScrollArea>

      <NewGroupDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onCreated={refreshGroups}
      />
    </div>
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
    <Card>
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
            <tr className="border-b border-border text-left text-xs text-muted-foreground">
              <th className="py-2 pr-4 font-medium">Department</th>
              <th className="py-2 font-medium">Permission</th>
            </tr>
          </thead>
          <tbody>
            {DEPARTMENTS.map((dept) => (
              <tr key={dept} className="border-b border-border">
                <td className="py-2 pr-4">{DEPARTMENT_LABEL[dept]}</td>
                <td className="py-2">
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