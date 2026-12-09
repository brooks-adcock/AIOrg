import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { Textarea } from '@/components/ui/textarea'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

type VariantConfig = {
  label?: string
  weight?: number
  prompt?: string
  replica_id?: string
  greeting?: string
}

type AgentConfigResponse = {
  id: string
  name: string
  agent_version_id: string
  version_num: number
  handler_ref: string
  config: {
    max_duration_sec?: number
    variants?: Record<string, VariantConfig>
  }
}

type SdrInspectorProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  agentId: string | null
  embedKey?: string
}

export function SdrInspector({
  open,
  onOpenChange,
  agentId,
  embedKey = 'pk_dogfood_inbound_sdr',
}: SdrInspectorProps) {
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [config, setConfig] = useState<AgentConfigResponse | null>(null)
  const [variantA, setVariantA] = useState<VariantConfig>({})
  const [variantB, setVariantB] = useState<VariantConfig>({})

  useEffect(() => {
    if (!open || !agentId) return
    let cancelled = false
    ;(async () => {
      setLoading(true)
      setError(null)
      try {
        const res = await fetch(`${apiBase}/v1/agents/${agentId}/config`)
        const data = (await res.json()) as AgentConfigResponse & { error?: string; detail?: string }
        if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`)
        if (cancelled) return
        setConfig(data)
        setVariantA(data.config?.variants?.A || {})
        setVariantB(data.config?.variants?.B || {})
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err))
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [open, agentId])

  async function save() {
    if (!agentId || !config) return
    setSaving(true)
    setError(null)
    try {
      const next = {
        ...config.config,
        variants: {
          ...(config.config.variants || {}),
          A: variantA,
          B: variantB,
        },
      }
      const res = await fetch(`${apiBase}/v1/agents/${agentId}/config`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ config: next, created_by: 'ui' }),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`)
      setConfig((prev) =>
        prev
          ? {
              ...prev,
              agent_version_id: data.agent_version_id,
              version_num: data.version_num,
              config: next,
            }
          : prev,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setSaving(false)
    }
  }

  const snippet = `<script src="${apiBase}/embed/aiorg-sdr.js"></script>\n<aiorg-sdr embed-key="${embedKey}" api-base="${apiBase}"></aiorg-sdr>`

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <SheetTitle>Inbound SDR</SheetTitle>
          <SheetDescription>
            Edit Variant A/B prompts and traffic weights. Saving creates a new agent version.
          </SheetDescription>
        </SheetHeader>

        <div className="mt-6 space-y-6 px-1">
          {loading ? <p className="text-sm text-muted-foreground">Loading…</p> : null}
          {error ? <p className="text-sm text-destructive">{error}</p> : null}

          {config ? (
            <>
              <p className="text-xs text-muted-foreground">
                {config.name} · v{config.version_num} · {config.handler_ref}
              </p>

              <VariantEditor title="Variant A" value={variantA} onChange={setVariantA} />
              <VariantEditor title="Variant B" value={variantB} onChange={setVariantB} />

              <div className="space-y-2">
                <Label>Embed snippet</Label>
                <Textarea readOnly value={snippet} className="min-h-24 font-mono text-xs" />
              </div>

              <Button onClick={save} disabled={saving}>
                {saving ? 'Saving…' : 'Save new version'}
              </Button>
            </>
          ) : null}
        </div>
      </SheetContent>
    </Sheet>
  )
}

function VariantEditor({
  title,
  value,
  onChange,
}: {
  title: string
  value: VariantConfig
  onChange: (next: VariantConfig) => void
}) {
  return (
    <div className="space-y-3 rounded-lg border border-border p-3">
      <p className="text-sm font-medium">{title}</p>
      <div className="grid gap-2">
        <Label>Label</Label>
        <Input
          value={value.label || ''}
          onChange={(e) => onChange({ ...value, label: e.target.value })}
        />
      </div>
      <div className="grid gap-2">
        <Label>Weight</Label>
        <Input
          type="number"
          value={value.weight ?? 0}
          onChange={(e) => onChange({ ...value, weight: Number(e.target.value) })}
        />
      </div>
      <div className="grid gap-2">
        <Label>Replica / face id</Label>
        <Input
          value={value.replica_id || ''}
          onChange={(e) => onChange({ ...value, replica_id: e.target.value })}
        />
      </div>
      <div className="grid gap-2">
        <Label>Greeting</Label>
        <Input
          value={value.greeting || ''}
          onChange={(e) => onChange({ ...value, greeting: e.target.value })}
        />
      </div>
      <div className="grid gap-2">
        <Label>Prompt (methodology + variation)</Label>
        <Textarea
          className="min-h-32"
          value={value.prompt || ''}
          onChange={(e) => onChange({ ...value, prompt: e.target.value })}
        />
      </div>
    </div>
  )
}
