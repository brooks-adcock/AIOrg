import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { PlusIcon } from 'lucide-react'

import {
  CopyTextButton,
  fetchRbacInvitations,
  fetchRbacUsers,
  queryErrorMessage,
  tableCellClass,
  tableHeadClass,
} from '@/components/access/access-shared'
import type { RbacGroup } from '@/components/access/users-access-view'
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
import { Separator } from '@/components/ui/separator'
import { apiBase, parseApiError } from '@/lib/api'
import { cn } from '@/lib/utils'

function InvitationStatusBadge({ status }: { status: string }) {
  const variant = status === 'pending' ? 'secondary' : 'outline'
  return <Badge variant={variant}>{status}</Badge>
}

export function TeamMembersCard({ groups }: { groups: RbacGroup[] }) {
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
                  const targetGroups =
                    inv.groups && inv.groups.length > 0
                      ? inv.groups.map((g) => ({ key: g.id, label: g.name }))
                      : inv.group_ids.map((id) => ({ key: id, label: id }))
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
                          {targetGroups.map((g) => (
                            <Badge key={g.key} variant="outline">
                              {g.label}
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

      <InviteMemberDialog open={inviteOpen} onOpenChange={setInviteOpen} groups={groups} />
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
                  <label key={g.id} className="flex cursor-pointer items-center gap-2 text-sm">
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
