import { ExternalLinkIcon } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'

import {
  entryTypeLabel,
  formatAiorgTokens,
  formatLedgerDate,
  formatUsdDetailed,
  tableCellClass,
  tableHeadClass,
  type BillingLedgerEntry,
} from './billing-api'

type BillingLedgerTableProps = {
  entries: BillingLedgerEntry[]
}

export function BillingLedgerTable({ entries }: BillingLedgerTableProps) {
  return (
    <section className="space-y-3">
      <h2 className="text-base font-semibold">Token ledger & invoices</h2>
      <div
        data-testid="billing-ledger-table"
        className="overflow-x-auto rounded-md border border-border"
      >
        <table className="w-full min-w-max border-collapse">
          <thead>
            <tr>
              <th className={tableHeadClass}>Date</th>
              <th className={tableHeadClass}>Type</th>
              <th className={tableHeadClass}>Description</th>
              <th className={tableHeadClass}>Token change</th>
              <th className={tableHeadClass}>Balance after</th>
              <th className={tableHeadClass}>USD paid</th>
              <th className={tableHeadClass}>Invoice</th>
            </tr>
          </thead>
          <tbody>
            {entries.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-3 py-6 text-center text-sm text-muted-foreground">
                  No ledger entries yet.
                </td>
              </tr>
            ) : (
              entries.map((entry) => {
                const delta =
                  entry.amount_tokens >= 0
                    ? `+${formatAiorgTokens(entry.amount_tokens)}`
                    : `−${formatAiorgTokens(Math.abs(entry.amount_tokens))}`
                const invoiceUrl = entry.hosted_invoice_url || entry.invoice_pdf_url || null
                const paidUsd = entry.paid_amount_usd ?? 0
                return (
                  <tr key={entry.id}>
                    <td className={tableCellClass}>{formatLedgerDate(entry.created_at)}</td>
                    <td className={tableCellClass}>
                      <Badge variant="outline">{entryTypeLabel(entry.entry_type)}</Badge>
                    </td>
                    <td className={cn(tableCellClass, 'max-w-xs')}>{entry.description}</td>
                    <td className={tableCellClass}>{delta}</td>
                    <td className={tableCellClass}>
                      {formatAiorgTokens(entry.balance_after_tokens)}
                    </td>
                    <td className={tableCellClass}>
                      {paidUsd > 0 ? formatUsdDetailed(paidUsd) : '—'}
                    </td>
                    <td className={tableCellClass}>
                      {invoiceUrl ? (
                        <a
                          href={invoiceUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline"
                        >
                          View
                          <ExternalLinkIcon className="size-3" />
                        </a>
                      ) : (
                        '—'
                      )}
                    </td>
                  </tr>
                )
              })
            )}
          </tbody>
        </table>
      </div>
    </section>
  )
}
