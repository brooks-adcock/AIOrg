import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { departmentLabel } from '@/lib/graph-types'

import {
  formatAiorgTokens,
  SOURCE_TYPE_LABEL,
  tableCellClass,
  tableHeadClass,
  type BillingUsageSummary,
} from './billing-api'

type BillingUsageSectionProps = {
  usage: BillingUsageSummary
}

export function BillingUsageSection({ usage }: BillingUsageSectionProps) {
  return (
    <section data-testid="billing-usage-breakdown" className="space-y-3">
      <h2 className="text-base font-semibold">Usage breakdown (AIOrg Tokens)</h2>
      <Tabs defaultValue="source">
        <TabsList>
          <TabsTrigger value="source">Source</TabsTrigger>
          <TabsTrigger value="department">Department</TabsTrigger>
          <TabsTrigger value="node">Node / Agent</TabsTrigger>
          <TabsTrigger value="daily">Daily burn</TabsTrigger>
        </TabsList>
        <TabsContent value="source">
          <UsageTable
            rows={usage.by_source.map((row) => ({
              key: row.source_type,
              label: SOURCE_TYPE_LABEL[row.source_type] ?? row.source_type,
              tokens: row.aiorg_tokens,
              events: row.event_count,
            }))}
            emptyMessage="No usage recorded for this period."
          />
        </TabsContent>
        <TabsContent value="department">
          <UsageTable
            rows={usage.by_department.map((row) => ({
              key: row.department,
              label: departmentLabel(row.department),
              tokens: row.aiorg_tokens,
              events: row.event_count,
            }))}
            emptyMessage="No department usage for this period."
          />
        </TabsContent>
        <TabsContent value="node">
          <UsageTable
            rows={usage.by_node.map((row) => ({
              key: row.agent_id,
              label: row.agent_name || row.agent_slug,
              sublabel: departmentLabel(row.department),
              tokens: row.aiorg_tokens,
              events: row.event_count,
            }))}
            emptyMessage="No per-node usage for this period."
          />
        </TabsContent>
        <TabsContent value="daily">
          {usage.daily_burn.length === 0 ? (
            <p className="text-sm text-muted-foreground">No daily burn recorded for this period.</p>
          ) : (
            <div className="overflow-x-auto rounded-md border border-border">
              <table className="w-full border-collapse">
                <thead>
                  <tr>
                    <th className={tableHeadClass}>Day</th>
                    <th className={tableHeadClass}>AIOrg Tokens burned</th>
                  </tr>
                </thead>
                <tbody>
                  {usage.daily_burn.map((row) => (
                    <tr key={row.day}>
                      <td className={tableCellClass}>{row.day}</td>
                      <td className={tableCellClass}>{formatAiorgTokens(row.aiorg_tokens)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </TabsContent>
      </Tabs>
    </section>
  )
}

function UsageTable({
  rows,
  emptyMessage,
}: {
  rows: Array<{
    key: string
    label: string
    sublabel?: string
    tokens: number
    events: number
  }>
  emptyMessage: string
}) {
  if (rows.length === 0) {
    return <p className="text-sm text-muted-foreground">{emptyMessage}</p>
  }
  return (
    <div className="overflow-x-auto rounded-md border border-border">
      <table className="w-full border-collapse">
        <thead>
          <tr>
            <th className={tableHeadClass}>Name</th>
            <th className={tableHeadClass}>AIOrg Tokens</th>
            <th className={tableHeadClass}>Events</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <td className={tableCellClass}>
                <div className="font-medium">{row.label}</div>
                {row.sublabel ? (
                  <div className="text-xs text-muted-foreground">{row.sublabel}</div>
                ) : null}
              </td>
              <td className={tableCellClass}>{formatAiorgTokens(row.tokens)}</td>
              <td className={tableCellClass}>{row.events.toLocaleString('en-US')}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
