import { useEffect } from 'react'
import type { DetailedHTMLProps, HTMLAttributes } from 'react'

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

export function Dogfood() {
  useEffect(() => {
    const src = `${apiBase.replace(/\/$/, '')}/embed/aiorg-sdr.js`
    if (document.querySelector(`script[src="${src}"]`)) return
    const script = document.createElement('script')
    script.src = src
    script.async = true
    document.body.appendChild(script)
  }, [])

  return (
    <section id="dogfood" className="scroll-mt-20 border-t border-border bg-surface/40">
      <div className="mx-auto grid max-w-6xl gap-12 px-6 py-24 lg:grid-cols-2 lg:items-center lg:gap-16">
        <div>
          <span className="flex items-center gap-2 text-sm text-muted-foreground">
            <span className="relative flex h-2 w-2">
              <span className="node-glow absolute inline-flex h-full w-full rounded-full bg-node-agent-specialist" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-node-agent-specialist" />
            </span>
            A virtual employee, on shift now
          </span>
          <h2 className="mt-4 text-3xl sm:text-4xl">We don’t demo it. We run on it.</h2>
          <p className="mt-4 max-w-md text-lg leading-relaxed text-muted-foreground">
            The salesperson you’re about to talk to is one of our own virtual employees,
            highlighted in violet above. It wasn’t staged for this page — it’s how our
            company works every day.
          </p>
          <p className="mt-4 max-w-md leading-relaxed text-muted-foreground">
            It runs on its own. We see everything it does, and we can step in anytime.
          </p>
        </div>

        {/* The embed, framed as a node with the specialist accent. */}
        <div
          className="rounded-xl border bg-surface-raised p-6"
          style={{ borderColor: 'var(--node-agent-specialist)', boxShadow: '0 0 0 1px var(--node-agent-specialist) inset' }}
        >
          <aiorg-sdr embed-key={embedKey} api-base={apiBase} label="Talk to AIOrg" />
          <p className="mt-4 text-sm text-muted-foreground">
            Embed key <code className="font-display">{embedKey}</code>
          </p>
        </div>
      </div>
    </section>
  )
}
