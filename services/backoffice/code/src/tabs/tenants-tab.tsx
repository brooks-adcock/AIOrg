import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, RefreshCw } from 'lucide-react'
import { useState } from 'react'

import {
  Button,
  Card,
  CardHeader,
  StatusBadge,
  TableShell,
  Td,
  TextInput,
  Th,
} from '../components/ui/primitives'
import {
  apiFetch,
  createBackofficeTenant,
  fetchSignupSettings,
  updateSignupSettings,
  type StatusBanner,
  type TenantDetail,
  type TenantSummary,
} from '../lib/api'
import {
  formatDateTime,
  formatNumber,
  formatPct,
  formatUsd,
  reasonValid,
} from '../lib/format'
import { cn } from '../lib/utils'

const DEFAULT_BLUEPRINT_SLUG = 'b2b_saas_default'
const FALLBACK_BLUEPRINTS = [{ slug: DEFAULT_BLUEPRINT_SLUG, name: 'B2B SaaS Default' }]

function nameToSlug(name: string): string {
  return name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
}

const selectClassName =
  'w-full rounded-md border border-input bg-background px-2.5 py-1.5 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'

export function TenantsTab({
  staffEmail,
  selectedTenantId,
  onSelectTenant,
  onBanner,
}: {
  staffEmail: string
  selectedTenantId: string | null
  onSelectTenant: (tenantId: string | null) => void
  onBanner: (b: StatusBanner) => void
}) {
  const queryClient = useQueryClient()

  const [marginOverrideInput, setMarginOverrideInput] = useState<string | null>(null)
  const [marginReason, setMarginReason] = useState('')

  const [deltaTokens, setDeltaTokens] = useState('')
  const [adjustReason, setAdjustReason] = useState('')

  const [lifecycleReason, setLifecycleReason] = useState('')
  const [purgeDays, setPurgeDays] = useState('30')
  const [purgeConfirmOpen, setPurgeConfirmOpen] = useState(false)
  const [purgeConfirmSlug, setPurgeConfirmSlug] = useState('')

  const [editedDefaultTokens, setEditedDefaultTokens] = useState<string | null>(null)
  const [editedAllowSelfSignup, setEditedAllowSelfSignup] = useState<boolean | null>(null)
  const [signupReason, setSignupReason] = useState('')

  const [createName, setCreateName] = useState('')
  const [createSlug, setCreateSlug] = useState('')
  const [slugTouched, setSlugTouched] = useState(false)
  const [editedInitialTokens, setEditedInitialTokens] = useState<string | null>(null)
  const [createBlueprint, setCreateBlueprint] = useState(DEFAULT_BLUEPRINT_SLUG)
  const [createAdminEmail, setCreateAdminEmail] = useState('')
  const [createReason, setCreateReason] = useState('')

  const signupSettingsQuery = useQuery({
    queryKey: ['backoffice', 'signup-settings', staffEmail],
    queryFn: () => fetchSignupSettings(staffEmail),
  })

  const tenantsQuery = useQuery({
    queryKey: ['backoffice', 'tenants', staffEmail],
    queryFn: () => apiFetch<{ tenants: TenantSummary[] }>('/v1/backoffice/tenants', staffEmail),
  })

  const detailQuery = useQuery({
    queryKey: ['backoffice', 'tenant-detail', staffEmail, selectedTenantId],
    enabled: Boolean(selectedTenantId),
    queryFn: () =>
      apiFetch<TenantDetail>(`/v1/backoffice/tenants/${selectedTenantId}`, staffEmail),
  })

  const invalidateAll = () => {
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'tenants'] })
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'tenant-detail'] })
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'overview'] })
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'margins'] })
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit'] })
    void queryClient.invalidateQueries({ queryKey: ['backoffice', 'signup-settings'] })
  }

  const updateSignupSettingsMutation = useMutation({
    mutationFn: (payload: {
      default_starter_tokens?: number
      allow_self_signup?: boolean
      reason: string
    }) => updateSignupSettings(staffEmail, payload),
    onSuccess: () => {
      setEditedDefaultTokens(null)
      setEditedAllowSelfSignup(null)
      setSignupReason('')
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'signup-settings'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit'] })
      onBanner({ kind: 'success', message: 'Signup and starter credit settings saved.' })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const createTenantMutation = useMutation({
    mutationFn: (payload: Parameters<typeof createBackofficeTenant>[1]) =>
      createBackofficeTenant(staffEmail, payload),
    onSuccess: (data) => {
      invalidateAll()
      handleSelectTenant(data.tenant_id)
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

  const updateMargin = useMutation({
    mutationFn: (payload: { tenantId: string; margin_pct: number | null; reason: string }) =>
      apiFetch(`/v1/backoffice/tenants/${payload.tenantId}/margin`, staffEmail, {
        method: 'PUT',
        body: JSON.stringify({ margin_pct: payload.margin_pct, reason: payload.reason }),
      }),
    onSuccess: (_data, vars) => {
      setMarginOverrideInput(null)
      setMarginReason('')
      invalidateAll()
      onBanner({
        kind: 'success',
        message:
          vars.margin_pct === null
            ? 'Tenant margin override cleared (using global default).'
            : `Tenant margin override saved (${vars.margin_pct}%).`,
      })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const adjustTokens = useMutation({
    mutationFn: (payload: { tenantId: string; delta_tokens: number; reason: string }) =>
      apiFetch(`/v1/backoffice/tenants/${payload.tenantId}/adjust-tokens`, staffEmail, {
        method: 'POST',
        body: JSON.stringify({
          delta_tokens: payload.delta_tokens,
          reason: payload.reason,
        }),
      }),
    onSuccess: (_data, vars) => {
      setDeltaTokens('')
      setAdjustReason('')
      invalidateAll()
      onBanner({
        kind: 'success',
        message: `Token balance adjusted by ${formatNumber(vars.delta_tokens, 0)} AIOrg Tokens.`,
      })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const flagDeletion = useMutation({
    mutationFn: (payload: { tenantId: string; purge_days: number; reason: string }) =>
      apiFetch(`/v1/backoffice/tenants/${payload.tenantId}/flag-deletion`, staffEmail, {
        method: 'POST',
        body: JSON.stringify({ purge_days: payload.purge_days, reason: payload.reason }),
      }),
    onSuccess: () => {
      setLifecycleReason('')
      invalidateAll()
      onBanner({ kind: 'success', message: 'Tenant flagged for deletion.' })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const restoreTenant = useMutation({
    mutationFn: (payload: { tenantId: string; reason: string }) =>
      apiFetch(`/v1/backoffice/tenants/${payload.tenantId}/restore`, staffEmail, {
        method: 'POST',
        body: JSON.stringify({ reason: payload.reason }),
      }),
    onSuccess: () => {
      setLifecycleReason('')
      invalidateAll()
      onBanner({ kind: 'success', message: 'Tenant restored to active status.' })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const purgeTenant = useMutation({
    mutationFn: (payload: { tenantId: string; reason: string }) =>
      apiFetch(`/v1/backoffice/tenants/${payload.tenantId}/purge`, staffEmail, {
        method: 'POST',
        body: JSON.stringify({ reason: payload.reason }),
      }),
    onSuccess: () => {
      setLifecycleReason('')
      setPurgeConfirmOpen(false)
      setPurgeConfirmSlug('')
      invalidateAll()
      onBanner({ kind: 'success', message: 'Tenant purged permanently.' })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const detail = detailQuery.data
  const marginDisplay =
    marginOverrideInput ?? (detail?.margin_pct != null ? String(detail.margin_pct) : '')

  const parsedMarginOverride = marginDisplay.trim() === '' ? null : Number(marginDisplay)
  const canSaveMarginOverride =
    Boolean(selectedTenantId) &&
    parsedMarginOverride !== null &&
    Number.isFinite(parsedMarginOverride) &&
    parsedMarginOverride >= 0 &&
    parsedMarginOverride < 100 &&
    reasonValid(marginReason) &&
    !updateMargin.isPending

  const canClearMarginOverride =
    Boolean(selectedTenantId) && reasonValid(marginReason) && !updateMargin.isPending

  const parsedDelta = Number(deltaTokens)
  const canAdjustTokens =
    Boolean(selectedTenantId) &&
    deltaTokens.trim() !== '' &&
    Number.isFinite(parsedDelta) &&
    parsedDelta !== 0 &&
    reasonValid(adjustReason) &&
    !adjustTokens.isPending

  const parsedPurgeDays = Math.max(1, Number.parseInt(purgeDays, 10) || 30)

  const signupSettings = signupSettingsQuery.data
  const defaultStarterTokensDisplay =
    editedDefaultTokens ??
    (signupSettings?.default_starter_tokens != null
      ? String(signupSettings.default_starter_tokens)
      : '')
  const allowSelfSignupDisplay =
    editedAllowSelfSignup ?? signupSettings?.allow_self_signup ?? false
  const signupModeLabel = allowSelfSignupDisplay
    ? 'Self-Signup Enabled'
    : 'Early Access — Self-Signup Disabled'
  const parsedDefaultStarterTokens = Number(defaultStarterTokensDisplay)
  const canSaveSignupSettings =
    reasonValid(signupReason) &&
    defaultStarterTokensDisplay.trim() !== '' &&
    Number.isFinite(parsedDefaultStarterTokens) &&
    parsedDefaultStarterTokens >= 0 &&
    !updateSignupSettingsMutation.isPending

  const initialTokensDisplay =
    editedInitialTokens ??
    (signupSettings?.default_starter_tokens != null
      ? String(signupSettings.default_starter_tokens)
      : '')
  const availableBlueprints =
    signupSettings?.available_blueprints?.length
      ? signupSettings.available_blueprints
      : FALLBACK_BLUEPRINTS

  const canCreateTenant =
    createName.trim() !== '' &&
    createSlug.trim() !== '' &&
    reasonValid(createReason) &&
    !createTenantMutation.isPending

  function handleSelectTenant(tenantId: string) {
    onSelectTenant(tenantId)
    setMarginOverrideInput(null)
    setMarginReason('')
    setDeltaTokens('')
    setAdjustReason('')
    setLifecycleReason('')
    setPurgeConfirmOpen(false)
    setPurgeConfirmSlug('')
  }

  return (
    <div className="space-y-6">
      <div className="grid gap-6 lg:grid-cols-2">
        <Card data-testid="backoffice-signup-settings-card">
          <CardHeader
            title="Onboarding & Starter Credit Settings"
            description={
              signupSettingsQuery.isLoading
                ? 'Loading signup settings…'
                : `Default starter tokens: ${signupSettings ? formatNumber(signupSettings.default_starter_tokens, 0) : '—'} · ${signupModeLabel}`
            }
          />
          <div className="space-y-3 p-4">
            {signupSettingsQuery.isError ? (
              <div className="text-sm text-destructive">{signupSettingsQuery.error.message}</div>
            ) : (
              <>
                <div>
                  <label className="mb-1 block text-xs text-muted-foreground">
                    Default starter tokens (AIOrg)
                  </label>
                  <TextInput
                    data-testid="signup-default-tokens-input"
                    type="number"
                    min="0"
                    step="1"
                    value={defaultStarterTokensDisplay}
                    onChange={(e) => setEditedDefaultTokens(e.target.value)}
                  />
                </div>
                <label className="flex cursor-pointer items-start gap-2 text-sm text-foreground">
                  <input
                    type="checkbox"
                    className="mt-0.5 h-4 w-4 rounded border border-input"
                    data-testid="signup-allow-self-signup-checkbox"
                    checked={allowSelfSignupDisplay}
                    onChange={(e) => setEditedAllowSelfSignup(e.target.checked)}
                  />
                  <span>
                    Allow self-service tenant signup
                    <span className="mt-0.5 block text-xs text-muted-foreground">
                      {signupModeLabel}
                    </span>
                  </span>
                </label>
                <div>
                  <label className="mb-1 block text-xs text-muted-foreground">
                    Audit reason (required)
                  </label>
                  <TextInput
                    data-testid="signup-settings-reason-input"
                    placeholder="Reason for signup settings change"
                    value={signupReason}
                    onChange={(e) => setSignupReason(e.target.value)}
                  />
                </div>
                <Button
                  type="button"
                  data-testid="save-signup-settings-btn"
                  disabled={!canSaveSignupSettings}
                  onClick={() =>
                    updateSignupSettingsMutation.mutate({
                      default_starter_tokens: parsedDefaultStarterTokens,
                      allow_self_signup: allowSelfSignupDisplay,
                      reason: signupReason.trim(),
                    })
                  }
                >
                  {updateSignupSettingsMutation.isPending ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : null}
                  Save Settings
                </Button>
              </>
            )}
          </div>
        </Card>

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
                createTenantMutation.mutate({
                  name: createName.trim(),
                  slug: createSlug.trim(),
                  reason: createReason.trim(),
                  blueprint_slug: createBlueprint,
                  ...(createAdminEmail.trim() ? { admin_email: createAdminEmail.trim() } : {}),
                  ...(Number.isFinite(parsedInitial) ? { initial_tokens: parsedInitial } : {}),
                })
              }}
            >
              {createTenantMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : null}
              Create Tenant
            </Button>
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader
          title="Tenants"
          description="Select a tenant to inspect Stripe profile, usage breakdown, ledger, margin override, token balance, or lifecycle."
          action={
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => void tenantsQuery.refetch()}
              disabled={tenantsQuery.isFetching}
            >
              <RefreshCw
                className={cn('h-3.5 w-3.5', tenantsQuery.isFetching && 'animate-spin')}
              />
              Refresh
            </Button>
          }
        />

        {tenantsQuery.isLoading ? (
          <div className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Loading tenants…
          </div>
        ) : tenantsQuery.isError ? (
          <div className="p-4 text-sm text-destructive">{tenantsQuery.error.message}</div>
        ) : (
          <TableShell data-testid="backoffice-tenants-table">
            <thead>
              <tr>
                <Th>Tenant</Th>
                <Th>Status</Th>
                <Th className="text-right">Token Balance</Th>
                <Th className="text-right">Effective Margin</Th>
                <Th className="text-right">Earned Rev</Th>
                <Th className="text-right">Metered COGS</Th>
                <Th className="text-right">Action</Th>
              </tr>
            </thead>
            <tbody>
              {(tenantsQuery.data?.tenants ?? []).map((t) => {
                const selected = t.tenant_id === selectedTenantId
                return (
                  <tr key={t.tenant_id} className={selected ? 'bg-accent/50' : undefined}>
                    <Td>
                      <div className="font-medium text-foreground">{t.name}</div>
                      <div className="font-mono text-xs text-muted-foreground">{t.slug}</div>
                    </Td>
                    <Td>
                      <StatusBadge status={t.status} />
                    </Td>
                    <Td className="text-right tabular-nums">
                      {formatNumber(t.token_balance, 0)}
                    </Td>
                    <Td className="text-right tabular-nums">
                      {formatPct(t.effective_margin_pct)}
                      {t.margin_pct !== null ? (
                        <span className="ml-1 text-xs text-muted-foreground">(override)</span>
                      ) : null}
                    </Td>
                    <Td className="text-right tabular-nums">
                      {formatUsd(t.total_earned_revenue_usd)}
                    </Td>
                    <Td className="text-right tabular-nums">
                      {formatUsd(t.total_metered_cogs_usd)}
                    </Td>
                    <Td className="text-right">
                      <Button
                        type="button"
                        size="sm"
                        variant={selected ? 'primary' : 'secondary'}
                        data-testid={`select-tenant-${t.slug}`}
                        onClick={() => handleSelectTenant(t.tenant_id)}
                      >
                        {selected ? 'Selected' : 'Inspect'}
                      </Button>
                    </Td>
                  </tr>
                )
              })}
            </tbody>
          </TableShell>
        )}
      </Card>

      {selectedTenantId ? (
        <Card data-testid="backoffice-tenant-detail">
          <CardHeader
            title={detail ? `${detail.name} (${detail.slug})` : 'Tenant Detail'}
            description={
              detail
                ? `Balance: ${formatNumber(detail.token_balance, 2)} AIOrg Tokens · Effective Margin: ${formatPct(detail.effective_margin_pct)}`
                : 'Loading tenant details…'
            }
            action={detail ? <StatusBadge status={detail.status} /> : null}
          />

          {detailQuery.isLoading ? (
            <div className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              Loading tenant detail…
            </div>
          ) : detailQuery.isError || !detail ? (
            <div className="p-4 text-sm text-destructive">
              {detailQuery.error?.message || 'Failed to load tenant detail'}
            </div>
          ) : (
            <div className="space-y-6 p-4">
              {detail.status === 'flagged_for_deletion' ? (
                <div className="rounded-md border border-status-pending/40 bg-status-pending/15 px-3 py-2 text-xs text-foreground">
                  Flagged for deletion on {formatDateTime(detail.flagged_for_deletion_at)}.
                  Scheduled purge: {formatDateTime(detail.purge_scheduled_at)}.
                </div>
              ) : null}

              <div className="grid gap-3 rounded-md border border-border bg-muted/20 p-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
                <div>
                  <div className="text-muted-foreground">Auth0 Org ID</div>
                  <div
                    className="mt-0.5 font-mono text-foreground"
                    data-testid="tenant-detail-auth0-org-id"
                  >
                    {detail.auth0_org_id || '—'}
                  </div>
                </div>
                <div>
                  <div className="text-muted-foreground">Stripe Customer</div>
                  <div className="mt-0.5 font-mono text-foreground">
                    {detail.stripe_customer_id || '—'}
                  </div>
                </div>
                <div>
                  <div className="text-muted-foreground">Saved Card</div>
                  <div className="mt-0.5 font-medium text-foreground">
                    {detail.payment_method_last4 ? (
                      <>
                        <span className="capitalize">{detail.payment_method_brand || 'Card'}</span>{' '}
                        •••• {detail.payment_method_last4}
                        {detail.payment_method_exp_month && detail.payment_method_exp_year
                          ? ` (${detail.payment_method_exp_month}/${detail.payment_method_exp_year})`
                          : ''}
                      </>
                    ) : (
                      'None on file'
                    )}
                  </div>
                </div>
                <div>
                  <div className="text-muted-foreground">Auto-reload</div>
                  <div className="mt-0.5 font-medium text-foreground">
                    {detail.auto_reload_enabled
                      ? `On · < ${formatNumber(detail.auto_reload_threshold_tokens, 0)} (${detail.auto_reload_pack_id})`
                      : 'Off'}
                  </div>
                </div>
                <div>
                  <div className="text-muted-foreground">Billing Email / Monthly Cap</div>
                  <div className="mt-0.5 font-medium text-foreground">
                    {detail.billing_email || '—'} ·{' '}
                    {detail.monthly_token_budget != null
                      ? `${formatNumber(detail.monthly_token_budget, 0)} tokens`
                      : 'No cap'}
                  </div>
                </div>
              </div>

              <div className="space-y-2 border-b border-border pb-5">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  Tenant Margin Override
                </h3>
                <div className="flex flex-wrap items-end gap-3">
                  <div className="w-36">
                    <label className="mb-1 block text-xs text-muted-foreground">
                      Override (%)
                    </label>
                    <TextInput
                      data-testid="tenant-margin-input"
                      type="number"
                      step="0.5"
                      min="0"
                      max="99.9"
                      placeholder="Default"
                      value={marginDisplay}
                      onChange={(e) => setMarginOverrideInput(e.target.value)}
                    />
                  </div>
                  <div className="min-w-56 flex-1">
                    <label className="mb-1 block text-xs text-muted-foreground">
                      Audit reason (required)
                    </label>
                    <TextInput
                      data-testid="tenant-margin-reason-input"
                      placeholder="Reason for tenant margin change"
                      value={marginReason}
                      onChange={(e) => setMarginReason(e.target.value)}
                    />
                  </div>
                  <Button
                    type="button"
                    data-testid="save-tenant-margin-btn"
                    disabled={!canSaveMarginOverride}
                    onClick={() =>
                      updateMargin.mutate({
                        tenantId: detail.tenant_id,
                        margin_pct: parsedMarginOverride,
                        reason: marginReason.trim(),
                      })
                    }
                  >
                    Save Override
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    data-testid="clear-tenant-margin-btn"
                    disabled={!canClearMarginOverride}
                    onClick={() =>
                      updateMargin.mutate({
                        tenantId: detail.tenant_id,
                        margin_pct: null,
                        reason: marginReason.trim(),
                      })
                    }
                  >
                    Clear Override
                  </Button>
                </div>
              </div>

              <div className="space-y-2 border-b border-border pb-5">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  Manual Token Balance Adjustment
                </h3>
                <div className="flex flex-wrap items-end gap-3">
                  <div className="w-44">
                    <label className="mb-1 block text-xs text-muted-foreground">
                      Delta AIOrg Tokens
                    </label>
                    <TextInput
                      data-testid="adjust-tokens-input"
                      type="number"
                      step="1"
                      placeholder="+50000 or -10000"
                      value={deltaTokens}
                      onChange={(e) => setDeltaTokens(e.target.value)}
                    />
                  </div>
                  <div className="min-w-56 flex-1">
                    <label className="mb-1 block text-xs text-muted-foreground">
                      Audit reason (required)
                    </label>
                    <TextInput
                      data-testid="adjust-tokens-reason-input"
                      placeholder="Reason for manual credit or debit"
                      value={adjustReason}
                      onChange={(e) => setAdjustReason(e.target.value)}
                    />
                  </div>
                  <Button
                    type="button"
                    data-testid="apply-adjust-tokens-btn"
                    disabled={!canAdjustTokens}
                    onClick={() =>
                      adjustTokens.mutate({
                        tenantId: detail.tenant_id,
                        delta_tokens: parsedDelta,
                        reason: adjustReason.trim(),
                      })
                    }
                  >
                    Apply Adjustment
                  </Button>
                </div>
              </div>

              <div className="space-y-3 border-b border-border pb-5">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  Tenant Lifecycle
                </h3>
                <div className="flex flex-wrap items-end gap-3">
                  <div className="min-w-64 flex-1">
                    <label className="mb-1 block text-xs text-muted-foreground">
                      Lifecycle reason (required)
                    </label>
                    <TextInput
                      data-testid="lifecycle-reason-input"
                      placeholder="Reason for flag, restore, or purge"
                      value={lifecycleReason}
                      onChange={(e) => setLifecycleReason(e.target.value)}
                    />
                  </div>
                  {detail.status === 'active' ? (
                    <>
                      <div className="w-28">
                        <label className="mb-1 block text-xs text-muted-foreground">
                          Purge days
                        </label>
                        <TextInput
                          type="number"
                          min="1"
                          value={purgeDays}
                          onChange={(e) => setPurgeDays(e.target.value)}
                        />
                      </div>
                      <Button
                        type="button"
                        variant="destructive"
                        data-testid="flag-deletion-btn"
                        disabled={!reasonValid(lifecycleReason) || flagDeletion.isPending}
                        onClick={() =>
                          flagDeletion.mutate({
                            tenantId: detail.tenant_id,
                            purge_days: parsedPurgeDays,
                            reason: lifecycleReason.trim(),
                          })
                        }
                      >
                        Flag for Deletion
                      </Button>
                    </>
                  ) : null}

                  {detail.status === 'flagged_for_deletion' ? (
                    <>
                      <Button
                        type="button"
                        variant="secondary"
                        data-testid="restore-tenant-btn"
                        disabled={!reasonValid(lifecycleReason) || restoreTenant.isPending}
                        onClick={() =>
                          restoreTenant.mutate({
                            tenantId: detail.tenant_id,
                            reason: lifecycleReason.trim(),
                          })
                        }
                      >
                        Restore Tenant
                      </Button>
                      <Button
                        type="button"
                        variant="destructive"
                        data-testid="open-purge-confirm-btn"
                        disabled={!reasonValid(lifecycleReason) || purgeTenant.isPending}
                        onClick={() => setPurgeConfirmOpen(true)}
                      >
                        Purge Now
                      </Button>
                    </>
                  ) : null}
                </div>

                {purgeConfirmOpen ? (
                  <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-xs">
                    <p className="font-medium text-foreground">
                      Permanent purge removes all tenant data, secrets, and storage objects. Type{' '}
                      <span className="font-mono">{detail.slug}</span> to confirm.
                    </p>
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <TextInput
                        className="max-w-56"
                        data-testid="purge-confirm-slug-input"
                        placeholder={detail.slug}
                        value={purgeConfirmSlug}
                        onChange={(e) => setPurgeConfirmSlug(e.target.value)}
                      />
                      <Button
                        type="button"
                        size="sm"
                        variant="destructive"
                        data-testid="confirm-purge-btn"
                        disabled={
                          purgeConfirmSlug.trim() !== detail.slug ||
                          !reasonValid(lifecycleReason) ||
                          purgeTenant.isPending
                        }
                        onClick={() =>
                          purgeTenant.mutate({
                            tenantId: detail.tenant_id,
                            reason: lifecycleReason.trim(),
                          })
                        }
                      >
                        Confirm Permanent Purge
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        onClick={() => {
                          setPurgeConfirmOpen(false)
                          setPurgeConfirmSlug('')
                        }}
                      >
                        Cancel
                      </Button>
                    </div>
                  </div>
                ) : null}
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                <div className="space-y-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    Usage by Source
                  </h3>
                  <div className="rounded-md border border-border">
                    <TableShell>
                      <thead>
                        <tr>
                          <Th>Source</Th>
                          <Th className="text-right">Tokens</Th>
                          <Th className="text-right">COGS</Th>
                          <Th className="text-right">Earned</Th>
                        </tr>
                      </thead>
                      <tbody>
                        {detail.usage_by_source_type.length === 0 ? (
                          <tr>
                            <Td colSpan={4} className="text-xs text-muted-foreground">
                              No metered usage yet.
                            </Td>
                          </tr>
                        ) : (
                          detail.usage_by_source_type.map((row) => (
                            <tr key={row.source_type ?? 'unknown'}>
                              <Td className="font-medium">{row.source_type ?? '—'}</Td>
                              <Td className="text-right tabular-nums">
                                {formatNumber(row.aiorg_tokens, 0)}
                              </Td>
                              <Td className="text-right tabular-nums">
                                {formatUsd(row.raw_cost_usd)}
                              </Td>
                              <Td className="text-right tabular-nums">
                                {formatUsd(row.cost_usd)}
                              </Td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </TableShell>
                  </div>
                </div>

                <div className="space-y-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    Usage by Provider
                  </h3>
                  <div className="rounded-md border border-border">
                    <TableShell>
                      <thead>
                        <tr>
                          <Th>Provider</Th>
                          <Th className="text-right">Tokens</Th>
                          <Th className="text-right">COGS</Th>
                          <Th className="text-right">Earned</Th>
                        </tr>
                      </thead>
                      <tbody>
                        {detail.usage_by_provider.length === 0 ? (
                          <tr>
                            <Td colSpan={4} className="text-xs text-muted-foreground">
                              No provider usage yet.
                            </Td>
                          </tr>
                        ) : (
                          detail.usage_by_provider.map((row) => (
                            <tr key={row.provider ?? 'unknown'}>
                              <Td className="font-medium">{row.provider ?? '—'}</Td>
                              <Td className="text-right tabular-nums">
                                {formatNumber(row.aiorg_tokens, 0)}
                              </Td>
                              <Td className="text-right tabular-nums">
                                {formatUsd(row.raw_cost_usd)}
                              </Td>
                              <Td className="text-right tabular-nums">
                                {formatUsd(row.cost_usd)}
                              </Td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </TableShell>
                  </div>
                </div>
              </div>

              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  Recent Token Ledger Entries
                </h3>
                <div className="rounded-md border border-border">
                  <TableShell>
                    <thead>
                      <tr>
                        <Th>Time</Th>
                        <Th>Type</Th>
                        <Th>Description</Th>
                        <Th className="text-right">Delta Tokens</Th>
                        <Th className="text-right">Balance After</Th>
                        <Th className="text-right">USD Paid</Th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.recent_ledger_entries.length === 0 ? (
                        <tr>
                          <Td colSpan={6} className="text-xs text-muted-foreground">
                            No ledger entries recorded.
                          </Td>
                        </tr>
                      ) : (
                        detail.recent_ledger_entries.slice(0, 15).map((entry) => (
                          <tr key={entry.id}>
                            <Td className="text-xs text-muted-foreground whitespace-nowrap">
                              {formatDateTime(entry.created_at)}
                            </Td>
                            <Td className="font-mono text-xs">{entry.entry_type}</Td>
                            <Td className="text-xs">{entry.description || '—'}</Td>
                            <Td className="text-right tabular-nums">
                              {entry.amount_tokens >= 0 ? '+' : ''}
                              {formatNumber(entry.amount_tokens, 2)}
                            </Td>
                            <Td className="text-right tabular-nums">
                              {formatNumber(entry.balance_after_tokens, 2)}
                            </Td>
                            <Td className="text-right tabular-nums">
                              {entry.paid_amount_usd ? formatUsd(entry.paid_amount_usd) : '—'}
                            </Td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </TableShell>
                </div>
              </div>

              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  Recent Audit Events for Tenant
                </h3>
                <div className="rounded-md border border-border">
                  <TableShell>
                    <thead>
                      <tr>
                        <Th>Time</Th>
                        <Th>Actor</Th>
                        <Th>Action</Th>
                        <Th>Reason</Th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.recent_audit_log.length === 0 ? (
                        <tr>
                          <Td colSpan={4} className="text-xs text-muted-foreground">
                            No staff audit events recorded for this tenant.
                          </Td>
                        </tr>
                      ) : (
                        detail.recent_audit_log.slice(0, 15).map((entry) => (
                          <tr key={entry.id}>
                            <Td className="text-xs text-muted-foreground whitespace-nowrap">
                              {formatDateTime(entry.created_at)}
                            </Td>
                            <Td className="text-xs">{entry.actor_id}</Td>
                            <Td className="font-mono text-xs">{entry.action}</Td>
                            <Td className="text-xs">{entry.reason || '—'}</Td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </TableShell>
                </div>
              </div>
            </div>
          )}
        </Card>
      ) : null}
    </div>
  )
}
