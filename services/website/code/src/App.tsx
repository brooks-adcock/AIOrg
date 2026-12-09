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

export default function App() {
  useEffect(() => {
    const src = `${apiBase.replace(/\/$/, '')}/embed/aiorg-sdr.js`
    if (document.querySelector(`script[src="${src}"]`)) return
    const script = document.createElement('script')
    script.src = src
    script.async = true
    document.body.appendChild(script)
  }, [])

  return (
    <main
      style={{
        minHeight: '100vh',
        margin: 0,
        padding: '48px 24px',
        fontFamily: 'ui-sans-serif, system-ui, sans-serif',
        background:
          'radial-gradient(circle at top left, #e8eef8, transparent 40%), linear-gradient(180deg, #f7f5f1 0%, #ece7df 100%)',
        color: '#171717',
      }}
    >
      <section style={{ maxWidth: 880, margin: '0 auto', display: 'grid', gap: 28 }}>
        <header style={{ display: 'grid', gap: 10 }}>
          <p style={{ margin: 0, letterSpacing: '0.08em', textTransform: 'uppercase', fontSize: 12, color: '#666' }}>
            AIOrg dogfood
          </p>
          <h1 style={{ margin: 0, fontSize: 'clamp(2.4rem, 6vw, 4rem)', lineHeight: 1.05 }}>AIOrg</h1>
          <p style={{ margin: 0, maxWidth: 540, fontSize: 18, lineHeight: 1.5, color: '#333' }}>
            Talk to our inbound SDR right now. The call reads mocked enablement context and lands a
            transcript in the org graph.
          </p>
        </header>

        <aiorg-sdr embed-key={embedKey} api-base={apiBase} label="Talk to our SDR" />

        <p style={{ margin: 0, fontSize: 13, color: '#666' }}>
          Embed key <code>{embedKey}</code> · API <code>{apiBase}</code>
        </p>
      </section>
    </main>
  )
}
