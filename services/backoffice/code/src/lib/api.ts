export const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'
export const defaultStaffEmail =
  import.meta.env.VITE_BACKOFFICE_STAFF_EMAIL || 'brooks@ceptionlabs.ai'

export type TabId = 'overview' | 'rates' | 'tenants' | 'audit'

export type StatusBanner = { kind: 'success' | 'error'; message: string } | null

export type MeResponse = {
  email: string
  display_name: string
  role: string
}

export type CogsRow = {
  source_type?: string
  provider?: string
  raw_cost_usd: number
  cost_usd: number
  aiorg_tokens: number
}

export type DailySeriesRow = {
  day: string
  earned_revenue_usd: number
  metered_cogs_usd: number
  tokens_burned: number
  prepaid_cash_collected_usd: number
}

export type OverviewTenantRow = {
  tenant_id: string
  slug: string
  name: string
  status: string
  token_balance: number
  effective_margin_pct: number
  period_aiorg_tokens: number
  period_earned_revenue_usd: number
  period_metered_cogs_usd: number
  period_prepaid_usd: number
}

export type AwsBilling = {
  source: string
  project_tag: string
  budget_name: string
  monthly_budget_usd: number
  mtd_spend_usd: number
  forecasted_month_end_usd: number
  budget_utilization_pct: number
  services: { service: string; cost_usd: number }[]
  note: string | null
}

export type OverviewResponse = {
  period_days: number
  prepaid_cash_collected_usd: number
  unearned_token_liability_tokens: number
  unearned_token_liability_usd: number
  earned_revenue_usd: number
  total_tokens_burned: number
  metered_cogs_usd: number
  gross_profit_usd: number
  gross_margin_pct: number | null
  default_margin_pct: number
  cogs_by_source: CogsRow[]
  cogs_by_provider: CogsRow[]
  daily_series: DailySeriesRow[]
  tenants: OverviewTenantRow[]
  aws_billing: AwsBilling
  metered_aws_cogs_usd: number
  unallocated_aws_overhead_usd: number
  net_margin_usd: number
  net_margin_pct: number | null
}

export type RateRow = {
  meter_key: string
  provider: string
  meter_kind: string
  unit: string
  display_unit: string
  display_multiplier: number
  raw_unit_cost_usd: number
  source: string
  last_synced_at: string | null
  updated_at: string | null
}

export type MarginOverrideRow = {
  tenant_id: string
  slug: string
  name: string
  margin_pct: number
  effective_margin_pct: number
}

export type MarginsResponse = {
  default_margin_pct: number
  updated_at: string | null
  updated_by: string | null
  tenant_margin_overrides: MarginOverrideRow[]
}

export type BlueprintOption = { slug: string; name: string; description?: string }

export type SignupSettingsResponse = {
  default_starter_tokens: number
  allow_self_signup: boolean
  available_blueprints: BlueprintOption[]
  updated_at?: string | null
  updated_by?: string | null
}

export type UpdateSignupSettingsPayload = {
  default_starter_tokens?: number
  allow_self_signup?: boolean
  reason: string
}

export type CreateBackofficeTenantPayload = {
  name: string
  slug: string
  initial_tokens?: number
  admin_email?: string
  blueprint_slug?: string
  reason: string
}

export type CreateBackofficeTenantResponse = {
  tenant_id: string
  slug: string
  name: string
  auth0_org_id?: string | null
  token_balance: number
  blueprint_slug?: string
  initial_invitation?: {
    invitation_id?: string
    email?: string
    invite_url?: string | null
  } | null
}

export type TenantSummary = {
  tenant_id: string
  slug: string
  name: string
  auth0_org_id?: string | null
  status: 'active' | 'flagged_for_deletion' | 'purged' | string
  token_balance: number
  margin_pct: number | null
  effective_margin_pct: number
  monthly_token_budget: number | null
  stripe_customer_id: string | null
  auto_reload_enabled: boolean
  billing_email: string | null
  flagged_for_deletion_at: string | null
  purge_scheduled_at: string | null
  purged_at: string | null
  total_tokens_burned: number
  total_earned_revenue_usd: number
  total_metered_cogs_usd: number
  total_prepaid_usd: number
}

export type TenantUsageBreakdownRow = {
  source_type?: string
  provider?: string
  aiorg_tokens: number
  raw_cost_usd: number
  cost_usd: number
  event_count: number
}

export type TenantLedgerEntry = {
  id: string
  entry_type: string
  amount_tokens: number
  balance_after_tokens: number
  paid_amount_usd: number | null
  description: string | null
  actor_id: string | null
  created_at: string
}

export type AuditEntry = {
  id: string
  actor_id: string
  action: string
  target_tenant_id: string | null
  resource_id: string | null
  reason: string | null
  before_state: unknown
  after_state: unknown
  created_at: string
}

export type TenantDetail = {
  tenant_id: string
  slug: string
  name: string
  auth0_org_id?: string | null
  status: 'active' | 'flagged_for_deletion' | 'purged' | string
  token_balance: number
  margin_pct: number | null
  effective_margin_pct: number
  monthly_token_budget: number | null
  stripe_customer_id: string | null
  stripe_default_payment_method_id: string | null
  payment_method_brand: string | null
  payment_method_last4: string | null
  payment_method_exp_month: number | null
  payment_method_exp_year: number | null
  auto_reload_enabled: boolean
  auto_reload_threshold_tokens: number
  auto_reload_pack_id: string
  billing_email: string | null
  flagged_for_deletion_at: string | null
  purge_scheduled_at: string | null
  purged_at: string | null
  usage_by_source_type: TenantUsageBreakdownRow[]
  usage_by_provider: TenantUsageBreakdownRow[]
  recent_ledger_entries: TenantLedgerEntry[]
  recent_audit_log: AuditEntry[]
}

let backofficeTokenGetter: (() => Promise<string>) | null = null

export function setBackofficeTokenGetter(getter: (() => Promise<string>) | null) {
  backofficeTokenGetter = getter
}

export async function apiFetch<T>(
  path: string,
  staffEmail: string,
  init?: RequestInit,
): Promise<T> {
  const headers = new Headers(init?.headers)
  if (backofficeTokenGetter) {
    const token = await backofficeTokenGetter()
    headers.set('Authorization', `Bearer ${token}`)
  } else {
    headers.set('X-Backoffice-Staff', staffEmail)
  }
  if (init?.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const res = await fetch(`${apiBase}${path}`, { ...init, headers })
  const text = await res.text()
  let parsed: unknown = null
  if (text) {
    try {
      parsed = JSON.parse(text)
    } catch {
      parsed = text
    }
  }
  if (!res.ok) {
    const detail =
      parsed && typeof parsed === 'object' && 'detail' in parsed
        ? String((parsed as { detail: unknown }).detail)
        : text || `HTTP ${res.status}`
    throw new Error(detail)
  }
  return parsed as T
}

export function fetchSignupSettings(staffEmail: string): Promise<SignupSettingsResponse> {
  return apiFetch<SignupSettingsResponse>('/v1/backoffice/signup-settings', staffEmail)
}

export function updateSignupSettings(
  staffEmail: string,
  payload: UpdateSignupSettingsPayload,
): Promise<SignupSettingsResponse> {
  return apiFetch<SignupSettingsResponse>('/v1/backoffice/signup-settings', staffEmail, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export function createBackofficeTenant(
  staffEmail: string,
  payload: CreateBackofficeTenantPayload,
): Promise<CreateBackofficeTenantResponse> {
  return apiFetch<CreateBackofficeTenantResponse>('/v1/backoffice/tenants', staffEmail, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}
