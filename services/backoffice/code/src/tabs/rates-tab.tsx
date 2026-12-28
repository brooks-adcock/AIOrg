import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, RefreshCw } from 'lucide-react'
import { useState } from 'react'

import {
  Button,
  Card,
  CardHeader,
  TableShell,
  Td,
  TextInput,
  Th,
} from '../components/ui/primitives'
import {
  apiFetch,
  type MarginsResponse,
  type RateRow,
  type StatusBanner,
} from '../lib/api'
import {
  displayUnitRate,
  formatDateTime,
  formatNumber,
  formatPct,
  reasonValid,
} from '../lib/format'

export function RatesTab({
  staffEmail,
  onBanner,
  onInspectTenant,
}: {
  staffEmail: string
  onBanner: (b: StatusBanner) => void
  onInspectTenant: (tenantId: string) => void
}) {
  const queryClient = useQueryClient()

  const ratesQuery = useQuery({
    queryKey: ['backoffice', 'rates', staffEmail],
    queryFn: () => apiFetch<{ rates: RateRow[] }>('/v1/backoffice/rates', staffEmail),
  })

  const marginsQuery = useQuery({
    queryKey: ['backoffice', 'margins', staffEmail],
    queryFn: () => apiFetch<MarginsResponse>('/v1/backoffice/margins', staffEmail),
  })

  const [globalMarginInput, setGlobalMarginInput] = useState<string | null>(null)
  const [globalMarginReason, setGlobalMarginReason] = useState('')

  const [editingKey, setEditingKey] = useState<string | null>(null)
  const [editCost, setEditCost] = useState('')
  const [editReason, setEditReason] = useState('')

  const syncMutation = useMutation({
    mutationFn: () =>
      apiFetch<{ synced_count?: number }>('/v1/backoffice/rates/sync', staffEmail, {
        method: 'POST',
      }),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'rates'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit'] })
      onBanner({
        kind: 'success',
        message: `Rates synced (${res.synced_count ?? 'ok'} entries checked).`,
      })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const saveGlobalMargin = useMutation({
    mutationFn: (payload: { default_margin_pct: number; reason: string }) =>
      apiFetch('/v1/backoffice/margins/global', staffEmail, {
        method: 'PATCH',
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      setGlobalMarginInput(null)
      setGlobalMarginReason('')
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'margins'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'overview'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'tenants'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit'] })
      onBanner({ kind: 'success', message: 'Global default margin updated.' })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const saveRate = useMutation({
    mutationFn: (payload: { meter_key: string; raw_unit_cost_usd: number; reason: string }) =>
      apiFetch(`/v1/backoffice/rates/${encodeURIComponent(payload.meter_key)}`, staffEmail, {
        method: 'PATCH',
        body: JSON.stringify({
          raw_unit_cost_usd: payload.raw_unit_cost_usd,
          reason: payload.reason,
        }),
      }),
    onSuccess: (_data, vars) => {
      setEditingKey(null)
      setEditCost('')
      setEditReason('')
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'rates'] })
      void queryClient.invalidateQueries({ queryKey: ['backoffice', 'audit'] })
      onBanner({ kind: 'success', message: `Rate updated for ${vars.meter_key}.` })
    },
    onError: (err: Error) => onBanner({ kind: 'error', message: err.message }),
  })

  const effectiveGlobalInput =
    globalMarginInput ??
    (marginsQuery.data ? String(marginsQuery.data.default_margin_pct) : '')

  const parsedGlobalMargin = Number(effectiveGlobalInput)
  const canSaveGlobalMargin =
    Number.isFinite(parsedGlobalMargin) &&
    parsedGlobalMargin >= 0 &&
    parsedGlobalMargin < 100 &&
    reasonValid(globalMarginReason) &&
    !saveGlobalMargin.isPending

  const parsedEditCost = Number(editCost)
  const canSaveRate =
    editingKey !== null &&
    Number.isFinite(parsedEditCost) &&
    parsedEditCost >= 0 &&
    reasonValid(editReason) &&
    !saveRate.isPending

  const marginOverrides = marginsQuery.data?.tenant_margin_overrides ?? []

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader
          title="Global Default Margin"
          description={
            marginsQuery.data
              ? `Current default: ${formatPct(marginsQuery.data.default_margin_pct)} · Updated ${formatDateTime(marginsQuery.data.updated_at)} by ${marginsQuery.data.updated_by || 'system'}`
              : 'Loading global margin…'
          }
        />
        <div className="flex flex-wrap items-end gap-3 p-4">
          <div className="w-36">
            <label className="mb-1 block text-xs font-medium text-muted-foreground">
              Margin (%)
            </label>
            <TextInput
              data-testid="global-margin-input"
              type="number"
              step="0.5"
              min="0"
              max="99.9"
              value={effectiveGlobalInput}
              onChange={(e) => setGlobalMarginInput(e.target.value)}
            />
          </div>
          <div className="min-w-64 flex-1">
            <label className="mb-1 block text-xs font-medium text-muted-foreground">
              Audit reason (required)
            </label>
            <TextInput
              data-testid="global-margin-reason-input"
              placeholder="Explain why default platform margin is changing"
              value={globalMarginReason}
              onChange={(e) => setGlobalMarginReason(e.target.value)}
            />
          </div>
          <Button
            type="button"
            data-testid="save-global-margin-btn"
            disabled={!canSaveGlobalMargin}
            onClick={() =>
              saveGlobalMargin.mutate({
                default_margin_pct: parsedGlobalMargin,
                reason: globalMarginReason.trim(),
              })
            }
          >
            {saveGlobalMargin.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
            Save Global Margin
          </Button>
        </div>
      </Card>

      <Card data-testid="backoffice-margin-overrides">
        <CardHeader
          title="Active Per-Tenant Margin Overrides"
          description="Tenants with custom gross-margin targets overriding the global default."
        />
        <TableShell>
          <thead>
            <tr>
              <Th>Tenant</Th>
              <Th className="text-right">Override Margin</Th>
              <Th className="text-right">Effective Margin</Th>
              <Th className="text-right">Action</Th>
            </tr>
          </thead>
          <tbody>
            {marginOverrides.length === 0 ? (
              <tr>
                <Td colSpan={4} className="text-muted-foreground">
                  All tenants currently inherit the global default margin.
                </Td>
              </tr>
            ) : (
              marginOverrides.map((row) => (
                <tr key={row.tenant_id}>
                  <Td>
                    <div className="font-medium text-foreground">{row.name}</div>
                    <div className="font-mono text-xs text-muted-foreground">{row.slug}</div>
                  </Td>
                  <Td className="text-right tabular-nums">{formatPct(row.margin_pct)}</Td>
                  <Td className="text-right tabular-nums">
                    {formatPct(row.effective_margin_pct)}
                  </Td>
                  <Td className="text-right">
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => onInspectTenant(row.tenant_id)}
                    >
                      Edit in Tenants
                    </Button>
                  </Td>
                </tr>
              ))
            )}
          </tbody>
        </TableShell>
      </Card>

      <Card>
        <CardHeader
          title="Provider Base Costs"
          description="Raw COGS rates stored in provider_base_costs. Manual overrides take effect immediately."
          action={
            <Button
              type="button"
              variant="secondary"
              size="sm"
              data-testid="sync-rates-btn"
              disabled={syncMutation.isPending}
              onClick={() => syncMutation.mutate()}
            >
              {syncMutation.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              Sync Rates Now
            </Button>
          }
        />

        {ratesQuery.isLoading ? (
          <div className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Loading rates…
          </div>
        ) : ratesQuery.isError ? (
          <div className="p-4 text-sm text-destructive">{ratesQuery.error.message}</div>
        ) : (
          <TableShell data-testid="backoffice-rates-table">
            <thead>
              <tr>
                <Th>Meter Key</Th>
                <Th>Provider</Th>
                <Th className="text-right">Raw Unit Cost (USD)</Th>
                <Th className="text-right">Display Rate</Th>
                <Th>Source</Th>
                <Th>Last Synced</Th>
                <Th className="text-right">Actions</Th>
              </tr>
            </thead>
            <tbody>
              {(ratesQuery.data?.rates ?? []).map((rate) => {
                const isEditing = editingKey === rate.meter_key
                return (
                  <tr key={rate.meter_key}>
                    <Td className="font-mono text-xs font-medium">{rate.meter_key}</Td>
                    <Td className="capitalize">{rate.provider}</Td>
                    <Td className="text-right font-mono text-xs tabular-nums">
                      {isEditing ? (
                        <div className="space-y-2 text-left">
                          <TextInput
                            data-testid="rate-cost-input"
                            type="number"
                            step="any"
                            min="0"
                            value={editCost}
                            onChange={(e) => setEditCost(e.target.value)}
                          />
                          <TextInput
                            data-testid="rate-reason-input"
                            placeholder="Audit reason (required)"
                            value={editReason}
                            onChange={(e) => setEditReason(e.target.value)}
                          />
                        </div>
                      ) : (
                        `$${rate.raw_unit_cost_usd}`
                      )}
                    </Td>
                    <Td className="text-right text-xs tabular-nums text-muted-foreground">
                      ${formatNumber(displayUnitRate(rate), 6)} {rate.display_unit}
                    </Td>
                    <Td>
                      <span className="rounded border border-border bg-muted/50 px-1.5 py-0.5 text-xs">
                        {rate.source}
                      </span>
                    </Td>
                    <Td className="text-xs text-muted-foreground">
                      {formatDateTime(rate.last_synced_at)}
                    </Td>
                    <Td className="text-right">
                      {isEditing ? (
                        <div className="flex justify-end gap-1.5">
                          <Button
                            type="button"
                            size="sm"
                            data-testid="save-rate-btn"
                            disabled={!canSaveRate}
                            onClick={() =>
                              saveRate.mutate({
                                meter_key: rate.meter_key,
                                raw_unit_cost_usd: parsedEditCost,
                                reason: editReason.trim(),
                              })
                            }
                          >
                            Save
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setEditingKey(null)
                              setEditCost('')
                              setEditReason('')
                            }}
                          >
                            Cancel
                          </Button>
                        </div>
                      ) : (
                        <Button
                          type="button"
                          size="sm"
                          variant="secondary"
                          data-testid={`edit-rate-${rate.meter_key}`}
                          onClick={() => {
                            setEditingKey(rate.meter_key)
                            setEditCost(String(rate.raw_unit_cost_usd))
                            setEditReason('')
                          }}
                        >
                          Edit
                        </Button>
                      )}
                    </Td>
                  </tr>
                )
              })}
            </tbody>
          </TableShell>
        )}
      </Card>
    </div>
  )
}
