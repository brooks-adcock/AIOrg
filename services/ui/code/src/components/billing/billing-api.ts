import { apiBase, parseApiError } from '@/lib/api'

export const AIORG_TOKENS_PER_USD = 10_000

export const CATALOG_PACK_ORDER = [
  'starter_100',
  'growth_500',
  'scale_2000',
  'enterprise_10000',
] as const

export const SOURCE_TYPE_LABEL: Record<string, string> = {
  agent_run: 'Agent run',
  chat_turn: 'Chat turn',
  agent_session: 'Agent session',
  document_commit: 'Document commit',
  compute: 'Compute',
  mcp_tool: 'MCP tool',
  embedding: 'Embedding',
}

export type BillingPeriodDays = 7 | 30 | 90

export type TokenPack = {
  pack_id: string
  name: string
  paid_usd: number
  bonus_pct: number
  tokens_granted: number
  usd_equivalent_value: number
}

export type BillingState = {
  tenant_id: string
  slug: string
  name: string
  status: string
  token_balance: number
  monthly_token_budget: number | null
  billing_email: string | null
  auto_reload_enabled: boolean
  auto_reload_threshold_tokens: number
  auto_reload_pack_id: string
  payment_method: {
    brand: string | null
    last4: string | null
    exp_month: number | null
    exp_year: number | null
  } | null
}

export type BillingUsageSummary = {
  period_days: number
  total_tokens: number
  by_source: Array<{ source_type: string; aiorg_tokens: number; event_count: number }>
  by_department: Array<{ department: string; aiorg_tokens: number; event_count: number }>
  by_node: Array<{
    agent_id: string
    agent_slug: string
    agent_name: string
    department: string
    aiorg_tokens: number
    event_count: number
  }>
  daily_burn: Array<{ day: string; aiorg_tokens: number }>
}

export type BillingLedgerEntry = {
  id: string
  entry_type: string
  amount_tokens: number
  balance_after_tokens: number
  paid_amount_usd: number | null
  bonus_pct: number | null
  pack_id: string | null
  description: string
  invoice_pdf_url: string | null
  hosted_invoice_url: string | null
  created_at: string
}

export type BillingOverviewResponse = {
  billing: BillingState
  packs: {
    catalog: TokenPack[]
    custom_limits: { min_usd: number; max_usd: number }
  }
  usage_summary: BillingUsageSummary
  ledger: BillingLedgerEntry[]
  is_admin: boolean
  stripe_publishable_key: string
}

export const tableHeadClass = 'border-b border-border px-3 py-2 text-left text-xs text-muted-foreground'
export const tableCellClass = 'border-b border-border px-3 py-2 align-top text-sm'

export function queryErrorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

export function formatAiorgTokens(value: number): string {
  return `${value.toLocaleString('en-US', { maximumFractionDigits: 2 })} AIOrg Tokens`
}

export function formatUsd(value: number): string {
  return value.toLocaleString('en-US', {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: 0,
  })
}

export function formatUsdDetailed(value: number): string {
  return value.toLocaleString('en-US', {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

export function bonusPctForAmount(paidUsd: number): number {
  if (paidUsd < 500) return 0
  if (paidUsd < 2000) return 5
  if (paidUsd < 10000) return 10
  return 15
}

export function calculateCustomPackPreview(paidUsd: number) {
  const bonus_pct = bonusPctForAmount(paidUsd)
  const usd_equivalent_value = paidUsd * (1 + bonus_pct / 100)
  const tokens_granted = usd_equivalent_value * AIORG_TOKENS_PER_USD
  return { bonus_pct, usd_equivalent_value, tokens_granted }
}

export function formatLedgerDate(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export function entryTypeLabel(entryType: string): string {
  return entryType
    .split('_')
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

export function packNameById(packs: TokenPack[], packId: string): string {
  return packs.find((p) => p.pack_id === packId)?.name ?? packId.replace(/_/g, ' ')
}

export async function fetchBillingOverview(
  days: BillingPeriodDays,
): Promise<BillingOverviewResponse> {
  const res = await fetch(`${apiBase}/v1/billing/overview?days=${days}`)
  if (!res.ok) throw new Error(await parseApiError(res))
  return (await res.json()) as BillingOverviewResponse
}

export async function createCheckoutSession(
  packId: string,
  customAmountUsd?: number,
): Promise<{ url: string }> {
  const body: { pack_id: string; custom_amount_usd?: number } = { pack_id: packId }
  if (packId === 'custom' && customAmountUsd != null) {
    body.custom_amount_usd = customAmountUsd
  }
  const res = await fetch(`${apiBase}/v1/billing/checkout-session`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(await parseApiError(res))
  const payload = (await res.json()) as { url?: string }
  if (!payload.url) throw new Error('No checkout URL returned')
  return { url: payload.url }
}

export async function createSetupSession(): Promise<{ url: string }> {
  const res = await fetch(`${apiBase}/v1/billing/setup-session`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  })
  if (!res.ok) throw new Error(await parseApiError(res))
  const payload = (await res.json()) as { url?: string }
  if (!payload.url) throw new Error('No setup URL returned')
  return { url: payload.url }
}

export async function createPortalSession(): Promise<{ url: string }> {
  const res = await fetch(`${apiBase}/v1/billing/portal-session`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  })
  if (!res.ok) throw new Error(await parseApiError(res))
  const payload = (await res.json()) as { url?: string }
  if (!payload.url) throw new Error('No portal URL returned')
  return { url: payload.url }
}

export async function patchBillingSettings(body: Record<string, unknown>): Promise<void> {
  const res = await fetch(`${apiBase}/v1/billing/settings`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(await parseApiError(res))
}
