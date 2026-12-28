import { useState } from 'react'

import { Button } from '@/components/ui/button'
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
import { apiBase, parseApiError, selectClassName, slugify } from '@/lib/api'
import type { AuthMode } from '@/lib/auth-fetch'
import { cn } from '@/lib/utils'

export type BlueprintOption = {
  slug: string
  name: string
  description?: string
}

type OnboardingTenantResponse = {
  slug: string
  auth0_org_id?: string
}

export function NewWorkspaceDialog({
  open,
  onOpenChange,
  availableBlueprints,
  authMode,
  onCreatedDevTenant,
  onCreatedAuth0Org,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  availableBlueprints: BlueprintOption[]
  authMode: AuthMode
  onCreatedDevTenant: (slug: string) => void
  onCreatedAuth0Org: (orgId: string) => void
}) {
  const [name, setName] = useState('')
  const [slug, setSlug] = useState('')
  const [slugEdited, setSlugEdited] = useState(false)
  const [blueprintSlug, setBlueprintSlug] = useState(
    availableBlueprints[0]?.slug ?? 'b2b_saas_default',
  )
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function handleOpenChange(nextOpen: boolean) {
    if (nextOpen) {
      setError(null)
      setSubmitting(false)
    }
    onOpenChange(nextOpen)
  }

  async function handleSubmit(event: { preventDefault: () => void }) {
    event.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      const res = await fetch(`${apiBase}/v1/onboarding/tenant`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: name.trim(),
          slug: slug.trim(),
          blueprint_slug: blueprintSlug,
        }),
      })
      if (!res.ok) {
        throw new Error(await parseApiError(res))
      }
      const data = (await res.json()) as OnboardingTenantResponse
      onOpenChange(false)
      setName('')
      setSlug('')
      setSlugEdited(false)
      if (authMode === 'auth0' && data.auth0_org_id) {
        onCreatedAuth0Org(data.auth0_org_id)
      } else if (data.slug) {
        onCreatedDevTenant(data.slug)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create workspace')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New Workspace</DialogTitle>
          <DialogDescription>
            Create a tenant workspace with the selected starter blueprint.
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={(e) => void handleSubmit(e)}>
          <div className="space-y-2">
            <Label htmlFor="workspace-name">Workspace name</Label>
            <Input
              id="workspace-name"
              value={name}
              onChange={(e) => {
                const nextName = e.target.value
                setName(nextName)
                if (!slugEdited) setSlug(slugify(nextName))
              }}
              required
              autoComplete="organization"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="workspace-slug">Slug</Label>
            <Input
              id="workspace-slug"
              value={slug}
              onChange={(e) => {
                setSlugEdited(true)
                setSlug(e.target.value)
              }}
              required
              pattern="[a-z0-9][a-z0-9-]{1,62}"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="workspace-blueprint">Blueprint</Label>
            <select
              id="workspace-blueprint"
              className={cn(selectClassName)}
              value={blueprintSlug}
              onChange={(e) => setBlueprintSlug(e.target.value)}
            >
              {availableBlueprints.map((bp) => (
                <option key={bp.slug} value={bp.slug}>
                  {bp.name}
                </option>
              ))}
            </select>
          </div>
          {error ? <p className="text-sm text-destructive">{error}</p> : null}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={submitting}>
              {submitting ? 'Creating…' : 'Create workspace'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
