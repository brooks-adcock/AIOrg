import { SiteStateProvider } from '@/lib/site-state'
import { SiteNav } from '@/components/site-nav'
import { Hero } from '@/components/hero'
import { EntryDoors } from '@/components/entry-doors'
import { Problem } from '@/components/problem'
import { LandSdr } from '@/components/land-sdr'
import { ExpandProduct } from '@/components/expand-product'
import { Cx } from '@/components/cx'
import { HowItHolds } from '@/components/how-it-holds'
import { Objections } from '@/components/objections'
import { Dogfood } from '@/components/dogfood'
import { EarlyAccess } from '@/components/early-access'
import { SiteFooter } from '@/components/site-footer'
import { SdrModal } from '@/components/sdr-modal'

export default function App() {
  return (
    <SiteStateProvider>
      <SiteNav />
      <main>
        <Hero />
        <EntryDoors />
        <Problem />
        <LandSdr />
        <ExpandProduct />
        <Cx />
        <HowItHolds />
        <Objections />
        <Dogfood />
        <EarlyAccess />
      </main>
      <SiteFooter />
      <SdrModal />
    </SiteStateProvider>
  )
}
