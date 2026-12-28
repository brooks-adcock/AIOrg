import { useEffect } from 'react'
import type { DetailedHTMLProps, HTMLAttributes } from 'react'
import { useSiteState } from '@/lib/site-state'

const apiBase = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8888'
const embedKey = import.meta.env.VITE_SDR_EMBED_KEY || 'pk_dogfood_inbound_sdr'

type AiorgSdrProps = DetailedHTMLProps<HTMLAttributes<HTMLElement>, HTMLElement> & {
  'embed-key'?: string
  'api-base'?: string
  variant?: string
  label?: string
}

declare module 'react' {
  namespace JSX {
    interface IntrinsicElements {
      'aiorg-sdr': AiorgSdrProps
    }
  }
}

/** Load the embed web component script once, the first time the modal opens. */
function useEmbedScript(active: boolean) {
  useEffect(() => {
    if (!active) return
    const src = `${apiBase.replace(/\/$/, '')}/embed/aiorg-sdr.js`
    if (document.querySelector(`script[src="${src}"]`)) return
    const script = document.createElement('script')
    script.src = src
    script.async = true
    document.body.appendChild(script)
  }, [active])
}

/**
 * Near-full-screen live SDR modal. Wraps the existing <aiorg-sdr> embed so the
 * video call fills the viewport instead of hiding in a corner. The embed script
 * itself is untouched — this is purely the website's presentation shell.
 */
export function SdrModal() {
  const { sdrOpen, closeSdr } = useSiteState()
  useEmbedScript(sdrOpen)

  // Lock body scroll and wire Escape-to-close while open.
  useEffect(() => {
    if (!sdrOpen) return
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') closeSdr()
    }
    window.addEventListener('keydown', onKey)
    return () => {
      document.body.style.overflow = prevOverflow
      window.removeEventListener('keydown', onKey)
    }
  }, [sdrOpen, closeSdr])

  if (!sdrOpen) return null

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Live call with the AIOrg inbound SDR"
      className="fixed inset-0 z-[100] flex items-center justify-center p-4 sm:p-6"
    >
      <div
        className="absolute inset-0 bg-background/85 backdrop-blur-sm"
        onClick={closeSdr}
        aria-hidden
      />

      <div
        className="relative flex h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border bg-surface-raised shadow-2xl"
        style={{
          borderColor: 'var(--node-agent-specialist)',
          boxShadow: '0 0 0 1px var(--node-agent-specialist) inset, 0 40px 120px -20px #000',
        }}
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-3.5">
          <span className="flex items-center gap-2 text-sm font-medium">
            <span className="relative flex h-2 w-2">
              <span className="node-glow absolute inline-flex h-full w-full rounded-full bg-node-agent-specialist" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-node-agent-specialist" />
            </span>
            Live call · AIOrg inbound SDR
          </span>
          <button
            type="button"
            onClick={closeSdr}
            className="rounded-lg border border-border-strong px-3 py-1.5 text-sm text-muted-foreground transition-colors hover:bg-surface hover:text-foreground"
          >
            Close
          </button>
        </div>

        <div className="flex flex-1 items-center justify-center overflow-auto p-5 sm:p-8">
          <div className="w-full">
            <aiorg-sdr embed-key={embedKey} api-base={apiBase} label="Start the call" />
          </div>
        </div>
      </div>
    </div>
  )
}
