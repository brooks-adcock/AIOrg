import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { selectClassName } from '@/lib/api'

import { formatUsd, type BillingState, type TokenPack } from './billing-api'

type BillingSettingsCardProps = {
  billing: BillingState
  catalogPacks: TokenPack[]
  isAdmin: boolean
  controlsDisabled: boolean
  onSave: (body: Record<string, unknown>) => Promise<void>
}

export function BillingSettingsCard({
  billing,
  catalogPacks,
  isAdmin,
  controlsDisabled,
  onSave,
}: BillingSettingsCardProps) {
  const [autoReloadEnabled, setAutoReloadEnabled] = useState(billing.auto_reload_enabled)
  const [autoReloadThreshold, setAutoReloadThreshold] = useState(
    String(billing.auto_reload_threshold_tokens ?? ''),
  )
  const [autoReloadPackId, setAutoReloadPackId] = useState(
    billing.auto_reload_pack_id || 'starter_100',
  )
  const [billingEmail, setBillingEmail] = useState(billing.billing_email ?? '')
  const [monthlyBudget, setMonthlyBudget] = useState(
    billing.monthly_token_budget != null ? String(billing.monthly_token_budget) : '',
  )
  const [clearMonthlyBudget, setClearMonthlyBudget] = useState(false)

  async function handleSave() {
    const threshold = Number.parseFloat(autoReloadThreshold)
    const trimmedEmail = billingEmail.trim()
    const body: Record<string, unknown> = {
      auto_reload_enabled: autoReloadEnabled,
      auto_reload_threshold_tokens: Number.isFinite(threshold) ? threshold : 0,
      auto_reload_pack_id: autoReloadPackId,
    }
    if (trimmedEmail) {
      body.billing_email = trimmedEmail
    } else if (billing.billing_email) {
      body.clear_billing_email = true
    }

    if (clearMonthlyBudget) {
      body.clear_monthly_token_budget = true
    } else if (monthlyBudget.trim()) {
      const budget = Number.parseFloat(monthlyBudget)
      if (Number.isFinite(budget)) body.monthly_token_budget = budget
    }
    await onSave(body)
  }

  return (
    <Card data-testid="billing-settings-form">
      <CardHeader className="px-4">
        <CardTitle className="text-base">Auto-reload & monthly budget</CardTitle>
        <CardDescription>
          Optional caps and automatic pack purchases when balance runs low.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 px-4 pb-4">
        <label className="flex cursor-pointer items-center gap-2 text-sm">
          <input
            data-testid="auto-reload-toggle"
            type="checkbox"
            className="size-4 rounded border border-input"
            checked={autoReloadEnabled}
            disabled={!isAdmin}
            onChange={(e) => setAutoReloadEnabled(e.target.checked)}
          />
          Enable auto-reload
        </label>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2">
            <Label htmlFor="auto-reload-threshold-input">Threshold (AIOrg Tokens)</Label>
            <Input
              id="auto-reload-threshold-input"
              data-testid="auto-reload-threshold-input"
              type="number"
              min={0}
              value={autoReloadThreshold}
              disabled={!isAdmin}
              onChange={(e) => setAutoReloadThreshold(e.target.value)}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="auto-reload-pack-select">Reload pack</Label>
            <select
              id="auto-reload-pack-select"
              data-testid="auto-reload-pack-select"
              className={selectClassName}
              value={autoReloadPackId}
              disabled={!isAdmin}
              onChange={(e) => setAutoReloadPackId(e.target.value)}
            >
              {catalogPacks.map((pack) => (
                <option key={pack.pack_id} value={pack.pack_id}>
                  {pack.name} ({formatUsd(pack.paid_usd)})
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-2">
            <Label htmlFor="billing-email-input">Billing email (optional)</Label>
            <Input
              id="billing-email-input"
              type="email"
              value={billingEmail}
              disabled={!isAdmin}
              onChange={(e) => setBillingEmail(e.target.value)}
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="monthly-budget-input">Monthly token budget (optional)</Label>
            <Input
              id="monthly-budget-input"
              type="number"
              min={0}
              value={monthlyBudget}
              disabled={!isAdmin || clearMonthlyBudget}
              onChange={(e) => setMonthlyBudget(e.target.value)}
            />
            <label className="flex items-center gap-2 text-xs text-muted-foreground">
              <input
                type="checkbox"
                className="size-4 rounded border border-input"
                checked={clearMonthlyBudget}
                disabled={!isAdmin}
                onChange={(e) => setClearMonthlyBudget(e.target.checked)}
              />
              Clear monthly budget cap on save
            </label>
          </div>
        </div>

        <Button
          data-testid="save-billing-settings-btn"
          type="button"
          disabled={controlsDisabled}
          onClick={() => void handleSave()}
        >
          Save Settings
        </Button>
      </CardContent>
    </Card>
  )
}
