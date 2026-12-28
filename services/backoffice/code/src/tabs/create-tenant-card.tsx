import { useMutation } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { useState } from 'react'

import { Button, Card, CardHeader, TextInput } from '../components/ui/primitives'
import {
  createBackofficeTenant,
  type CreateBackofficeTenantResponse,
  type SignupSettingsResponse,
  type StatusBanner,
} from '../lib/api'
import { formatNumber, reasonValid } from '../lib/format'

const DEFAULT_BLUEPRINT_SLUG = 'b2b_saas_default'
const FALLBACK_BLUEPRINTS = [{ slug: DEFAULT_BLUEPRINT_SLUG, name: 'B2B SaaS Default' }]

const selectClassName =
  'w-full rounded-md border border-input bg-background px-2.5 py-1.5 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'

function nameToSlug(name: string): string {
  return name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
}

export function CreateTenantCard({
  staffEmail,
  signupSettings,
  onCreated,
  onBanner,
}: {
  staffEmail: string
  signupSettings: SignupSettingsResponse | undefined
  onCreated: (data: CreateBackofficeTenantResponse) => void
  onBanner: (b: StatusBanner) => void
}) {
  const [createName, setCreateName] = useState('')
  const [createSlug, setCreateSlug] = useState('')
  const [slugTouched, setSlugTouched] = useState(false)
  const [editedInitialTokens, setEditedInitialTokens] = useState<string | null>(null)
  const [createBlueprint, setCreateBlueprint] = useState(DEFAULT_BLUEPRINT_SLUG)
  const [createAdminEmail, setCreateAdminEmail] = useState('')
  const [createReason, setCreateReason] = useState('')

  const mutation = useMutation({
    mutationFn: (payload: Parameters<typeof createBackofficeTenant>[1]) =>
      createBackofficeTenant(staffEmail, payload),
    onSuccess: (data) => {
      onCreated(data)
      setCreateName('')
      setCreateSlug('')
      setSlugTouched(false)
      setEditedInitialTokens(null)
      setCreateBlueprint(DEFAULT_BLUEPRINT_SLUG)
      setCreateAdminEmail('')
      setCreateReason('')
      onBanner({
        kind: 'success',
        message: `Tenant "${data.name}" created (${data.slug}) with ${formatNumber(data.token_balance, 0)} starter tokens.`,
      })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const initialTokensDisplay =
    editedInitialTokens ??
    (signupSettings?.default_starter_tokens != null
      ? String(signupSettings.default_starter_tokens)
      : '')
  const availableBlueprints = signupSettings?.available_blueprints?.length
    ? signupSettings.available_blueprints
    : FALLBACK_BLUEPRINTS

  const canCreateTenant =
    createName.trim() !== '' &&
    createSlug.trim() !== '' &&
    reasonValid(createReason) &&
    !mutation.isPending

  return (
    <Card data-testid="backoffice-create-tenant-card">
      <CardHeader
        title="Create EA Tenant"
        description="Provision an Early Access tenant with starter credits and optional admin invite."
      />
      <div className="space-y-3 p-4">
        <div>
          <label className="mb-1 block text-xs text-muted-foreground">Tenant name</label>
          <TextInput
            data-testid="create-tenant-name-input"
            placeholder="Acme Corp"
            value={createName}
            onChange={(e) => {
              const name = e.target.value
              setCreateName(name)
              if (!slugTouched) setCreateSlug(nameToSlug(name))
            }}
          />
        </div>
        <div>
          <label className="mb-1 block text-xs text-muted-foreground">Slug</label>
          <TextInput
            data-testid="create-tenant-slug-input"
            value={createSlug}
            onChange={(e) => {
              setSlugTouched(true)
              setCreateSlug(e.target.value)
            }}
          />
        </div>
        <div>
          <label className="mb-1 block text-xs text-muted-foreground">Initial tokens</label>
          <TextInput
            data-testid="create-tenant-tokens-input"
            type="number"
            min="0"
            step="1"
            value={initialTokensDisplay}
            onChange={(e) => setEditedInitialTokens(e.target.value)}
          />
        </div>
        <div>
          <label className="mb-1 block text-xs text-muted-foreground">Blueprint</label>
          <select
            data-testid="create-tenant-blueprint-select"
            className={selectClassName}
            value={createBlueprint}
            onChange={(e) => setCreateBlueprint(e.target.value)}
          >
            {availableBlueprints.map((bp) => (
              <option key={bp.slug} value={bp.slug}>
                {bp.name}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="mb-1 block text-xs text-muted-foreground">
            Admin email (optional)
          </label>
          <TextInput
            data-testid="create-tenant-admin-email-input"
            type="email"
            placeholder="founder@acme.example"
            value={createAdminEmail}
            onChange={(e) => setCreateAdminEmail(e.target.value)}
          />
        </div>
        <div>
          <label className="mb-1 block text-xs text-muted-foreground">
            Audit reason (required)
          </label>
          <TextInput
            data-testid="create-tenant-reason-input"
            placeholder="Early Access onboarding"
            value={createReason}
            onChange={(e) => setCreateReason(e.target.value)}
          />
        </div>
        <Button
          type="button"
          data-testid="create-tenant-submit-btn"
          disabled={!canCreateTenant}
          onClick={() => {
            const parsedInitial = Number(initialTokensDisplay)
            mutation.mutate({
              name: createName.trim(),
              slug: createSlug.trim(),
              reason: createReason.trim(),
              blueprint_slug: createBlueprint,
              ...(createAdminEmail.trim() ? { admin_email: createAdminEmail.trim() } : {}),
              ...(Number.isFinite(parsedInitial) ? { initial_tokens: parsedInitial } : {}),
            })
          }}
        >
          {mutation.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
          Create Tenant
        </Button>
      </div>
    </Card>
  )
}
