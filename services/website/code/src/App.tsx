import { SiteNav } from '@/components/site-nav'
import { Hero } from '@/components/hero'
import { GraphSection } from '@/components/graph-section'
import { HowItWorks } from '@/components/how-it-works'
import { Provenance } from '@/components/provenance'
import { Dogfood } from '@/components/dogfood'
import { SiteFooter } from '@/components/site-footer'

export default function App() {
  return (
    <>
      <SiteNav />
      <main>
        <Hero />
        <GraphSection />
        <HowItWorks />
        <Provenance />
        <Dogfood />
      </main>
      <SiteFooter />
    </>
  )
}
