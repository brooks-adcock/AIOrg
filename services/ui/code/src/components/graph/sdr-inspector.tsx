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
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { useAuth } from '@/lib/auth'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'

/** Tavus stock faces — Studio looks for neutral backdrops (Phoenix-4.5 where available). */
const STOCK_FACES: { id: string; label: string }[] = [
  { id: 'r3eedfad2a2f', label: 'Celine — Studio (neutral)' },
  { id: 'r3f4182ef554', label: 'Lucas — Studio (neutral)' },
  { id: 'rd9b169b334e', label: 'Lucy — Studio (neutral)' },
  { id: 'r4b03c679d42', label: 'Joyce — default stock' },
  { id: 'rc9cff32ceba', label: 'Anna — Casual' },
  { id: 'r5d40691d88d', label: 'Celine — Casual' },
]

const CUSTOM_FACE = '__custom__'

export type VariantConfig = {
  label?: string
  weight?: number
  prompt?: string
  replica_id?: string
  greeting?: string
  tts_speed?: number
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
  embedKey,
}: SdrInspectorProps) {
  const { activeTenantSlug } = useAuth()
  const resolvedEmbedKey = embedKey ?? embedKeyForAgentSlug('inbound-sdr', activeTenantSlug)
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

  const snippet = tavusEmbedSnippet(resolvedEmbedKey)

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <SheetTitle>Inbound SDR</SheetTitle>
          <SheetDescription>
            Edit variant prompts, face look, and speech pace. Saving creates a new agent version.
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

              <TavusConversationEditor
                variantA={variantA}
                variantB={variantB}
                onVariantAChange={setVariantA}
                onVariantBChange={setVariantB}
              />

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

export type TavusConversationEditorProps = {
  variantA: VariantConfig
  variantB: VariantConfig
  onVariantAChange: (next: VariantConfig) => void
  onVariantBChange: (next: VariantConfig) => void
  disabled?: boolean
}

export function TavusConversationEditor({
  variantA,
  variantB,
  onVariantAChange,
  onVariantBChange,
  disabled,
}: TavusConversationEditorProps) {
  const [activeTab, setActiveTab] = useState('A')

  return (
    <Tabs value={activeTab} onValueChange={setActiveTab} className="w-full">
      <TabsList className="w-full">
        <TabsTrigger value="A" className="flex-1" disabled={disabled}>
          Variant A
          {variantA.label ? ` · ${variantA.label}` : ''}
        </TabsTrigger>
        <TabsTrigger value="B" className="flex-1" disabled={disabled}>
          Variant B
          {variantB.label ? ` · ${variantB.label}` : ''}
        </TabsTrigger>
      </TabsList>
      <TabsContent value="A" className="mt-3">
        <VariantEditor value={variantA} onChange={onVariantAChange} disabled={disabled} />
      </TabsContent>
      <TabsContent value="B" className="mt-3">
        <VariantEditor value={variantB} onChange={onVariantBChange} disabled={disabled} />
      </TabsContent>
    </Tabs>
  )
}

export function tavusEmbedSnippet(embedKey: string): string {
  return `<script src="${apiBase}/embed/aiorg-sdr.js"></script>\n<aiorg-sdr embed-key="${embedKey}" api-base="${apiBase}"></aiorg-sdr>`
}

export function embedKeyForAgentSlug(slug: string | undefined, tenantSlug?: string): string {
  const resolvedTenant = tenantSlug || 'default'
  if (slug === 'in-app-ai-support') return `pk_${resolvedTenant}_in_app_support`
  return `pk_${resolvedTenant}_inbound_sdr`
}

function VariantEditor({
  value,
  onChange,
  disabled,
}: {
  value: VariantConfig
  onChange: (next: VariantConfig) => void
  disabled?: boolean
}) {
  const faceId = value.replica_id || ''
  const known = STOCK_FACES.some((f) => f.id === faceId)
  const selectValue = !faceId ? STOCK_FACES[0].id : known ? faceId : CUSTOM_FACE

  return (
    <div className="space-y-3 rounded-lg border border-border p-3">
      <div className="grid gap-2">
        <Label>Label</Label>
        <Input
          value={value.label || ''}
          disabled={disabled}
          onChange={(e) => onChange({ ...value, label: e.target.value })}
        />
      </div>
      <div className="grid gap-2">
        <Label>Weight</Label>
        <Input
          type="number"
          disabled={disabled}
          value={value.weight ?? 0}
          onChange={(e) => onChange({ ...value, weight: Number(e.target.value) })}
        />
      </div>
      <div className="grid gap-2">
        <Label>Face / backdrop</Label>
        <select
          disabled={disabled}
          className="h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50"
          value={selectValue}
          onChange={(e) => {
            const next = e.target.value
            if (next === CUSTOM_FACE) {
              onChange({ ...value, replica_id: faceId && !known ? faceId : '' })
              return
            }
            onChange({ ...value, replica_id: next })
          }}
        >
          {STOCK_FACES.map((face) => (
            <option key={face.id} value={face.id}>
              {face.label}
            </option>
          ))}
          <option value={CUSTOM_FACE}>Custom face id…</option>
        </select>
        <p className="text-xs text-muted-foreground">
          Prefer Studio faces for a neutral backdrop instead of a home/office room.
        </p>
      </div>
      {selectValue === CUSTOM_FACE ? (
        <div className="grid gap-2">
          <Label>Custom face id</Label>
          <Input
            value={value.replica_id || ''}
            disabled={disabled}
            placeholder="r…"
            onChange={(e) => onChange({ ...value, replica_id: e.target.value })}
          />
        </div>
      ) : null}
      <div className="grid gap-2">
        <Label>Speech pace ({(value.tts_speed ?? 1.15).toFixed(2)})</Label>
        <Input
          type="range"
          disabled={disabled}
          min={0.7}
          max={1.2}
          step={0.05}
          value={value.tts_speed ?? 1.15}
          onChange={(e) => onChange({ ...value, tts_speed: Number(e.target.value) })}
        />
        <p className="text-xs text-muted-foreground">0.7 slowest · 1.0 default · 1.2 fastest</p>
      </div>
      <div className="grid gap-2">
        <Label>Greeting</Label>
        <Input
          value={value.greeting || ''}
          disabled={disabled}
          onChange={(e) => onChange({ ...value, greeting: e.target.value })}
        />
      </div>
      <div className="grid gap-2">
        <Label>Prompt (methodology + variation)</Label>
        <Textarea
          className="min-h-32"
          disabled={disabled}
          value={value.prompt || ''}
          onChange={(e) => onChange({ ...value, prompt: e.target.value })}
        />
      </div>
    </div>
  )
}
