import { SiteNav } from '@/components/site-nav'
import { Hero } from '@/components/hero'
import { Problem } from '@/components/problem'
import { LandSdr } from '@/components/land-sdr'
import { ExpandProduct } from '@/components/expand-product'
import { HowItHolds } from '@/components/how-it-holds'
import { Objections } from '@/components/objections'
import { Dogfood } from '@/components/dogfood'
import { SiteFooter } from '@/components/site-footer'

export default function App() {
  return (
    <>
      <SiteNav />
      <main>
        <Hero />
        <Problem />
        <LandSdr />
        <ExpandProduct />
        <HowItHolds />
        <Objections />
        <Dogfood />
      </main>
      <SiteFooter />
    </>
  )
}
