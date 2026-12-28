import { useMemo, useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'

import {
  calculateCustomPackPreview,
  formatAiorgTokens,
  formatUsd,
  type TokenPack,
} from './billing-api'

type BillingPacksSectionProps = {
  catalogPacks: TokenPack[]
  customLimits: { min_usd: number; max_usd: number }
  isAdmin: boolean
  controlsDisabled: boolean
  onBuyPack: (packId: string, customAmountUsd?: number) => Promise<void>
}

export function BillingPacksSection({
  catalogPacks,
  customLimits,
  isAdmin,
  controlsDisabled,
  onBuyPack,
}: BillingPacksSectionProps) {
  const [customAmountRaw, setCustomAmountRaw] = useState('100')

  const customAmountUsd = useMemo(() => {
    const n = Number.parseFloat(customAmountRaw)
    return Number.isFinite(n) ? n : null
  }, [customAmountRaw])

  const customAmountValid =
    customAmountUsd != null &&
    customAmountUsd >= customLimits.min_usd &&
    customAmountUsd <= customLimits.max_usd

  const customPreview = useMemo(() => {
    if (!customAmountValid || customAmountUsd == null) return null
    return calculateCustomPackPreview(customAmountUsd)
  }, [customAmountUsd, customAmountValid])

  return (
    <section data-testid="billing-packs-section" className="space-y-4">
      <div>
        <h2 className="text-base font-semibold">Buy AIOrg Token Packs</h2>
        <p className="text-sm text-muted-foreground">
          Prepaid packs add AIOrg Tokens to your balance. USD prices are processed by Stripe.
        </p>
      </div>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {catalogPacks.map((pack) => (
          <Card key={pack.pack_id}>
            <CardHeader className="gap-1 px-4 py-0 pt-4">
              <CardTitle className="text-base">{pack.name}</CardTitle>
              <CardDescription className="text-lg font-semibold text-foreground">
                {formatUsd(pack.paid_usd)}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3 px-4 pb-4">
              {pack.bonus_pct > 0 ? (
                <Badge variant="secondary">+{pack.bonus_pct}% bonus</Badge>
              ) : null}
              <p className="text-sm">{formatAiorgTokens(pack.tokens_granted)}</p>
              <Button
                data-testid={`buy-pack-${pack.pack_id}`}
                type="button"
                size="sm"
                className="w-full"
                disabled={controlsDisabled}
                onClick={() => void onBuyPack(pack.pack_id)}
              >
                Buy
              </Button>
            </CardContent>
          </Card>
        ))}
      </div>

      <Card>
        <CardHeader className="px-4">
          <CardTitle className="text-base">Custom top-up</CardTitle>
          <CardDescription>
            {formatUsd(customLimits.min_usd)}–{formatUsd(customLimits.max_usd)} — tier bonus
            applies automatically.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4 px-4 pb-4 sm:flex-row sm:items-end">
          <div className="min-w-0 flex-1 space-y-2">
            <Label htmlFor="custom-amount-input">Amount (USD)</Label>
            <Input
              id="custom-amount-input"
              data-testid="custom-amount-input"
              type="number"
              min={customLimits.min_usd}
              max={customLimits.max_usd}
              step="1"
              value={customAmountRaw}
              disabled={!isAdmin}
              onChange={(e) => setCustomAmountRaw(e.target.value)}
            />
          </div>
          <div className="min-w-0 flex-1 space-y-1 text-sm">
            {customPreview ? (
              <>
                <p>
                  Bonus:{' '}
                  <span className="font-medium text-foreground">
                    {customPreview.bonus_pct > 0 ? `+${customPreview.bonus_pct}%` : 'None'}
                  </span>
                </p>
                <p className="font-medium text-foreground">
                  {formatAiorgTokens(customPreview.tokens_granted)}
                </p>
              </>
            ) : (
              <p className="text-muted-foreground">
                Enter {formatUsd(customLimits.min_usd)}–{formatUsd(customLimits.max_usd)} for a
                preview.
              </p>
            )}
          </div>
          <Button
            data-testid="buy-pack-custom"
            type="button"
            disabled={controlsDisabled || !customAmountValid}
            onClick={() => customAmountUsd != null && void onBuyPack('custom', customAmountUsd)}
          >
            Buy Custom Pack
          </Button>
        </CardContent>
      </Card>
    </section>
  )
}
