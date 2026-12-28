import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from 'react'

/** Roles mirror the three website entry points (plus exec / other). */
export type EaRole = 'sales' | 'product' | 'cx' | 'exec' | 'other'

interface SiteState {
  /** The last role a visitor self-selected via an entry door or section CTA. */
  requestedRole: EaRole | null
  /** Bumps on every openEarlyAccess call so the form can re-sync its fields. */
  requestNonce: number
  /** Scroll to the Early Access form, optionally pre-filling the role. */
  openEarlyAccess: (role?: EaRole) => void
  /** Whether the near-full-screen live SDR modal is open. */
  sdrOpen: boolean
  openSdr: () => void
  closeSdr: () => void
}

const SiteStateContext = createContext<SiteState | null>(null)

export function SiteStateProvider({ children }: { children: ReactNode }) {
  const [requestedRole, setRequestedRole] = useState<EaRole | null>(null)
  const [requestNonce, setRequestNonce] = useState(0)
  const [sdrOpen, setSdrOpen] = useState(false)

  const openEarlyAccess = useCallback((role?: EaRole) => {
    if (role) setRequestedRole(role)
    setRequestNonce((n) => n + 1)
    // Defer the scroll so a role-driven re-render settles first.
    requestAnimationFrame(() => {
      document
        .getElementById('early-access')
        ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }, [])

  const openSdr = useCallback(() => setSdrOpen(true), [])
  const closeSdr = useCallback(() => setSdrOpen(false), [])

  const value = useMemo<SiteState>(
    () => ({
      requestedRole,
      requestNonce,
      openEarlyAccess,
      sdrOpen,
      openSdr,
      closeSdr,
    }),
    [requestedRole, requestNonce, openEarlyAccess, sdrOpen, openSdr, closeSdr],
  )

  return <SiteStateContext.Provider value={value}>{children}</SiteStateContext.Provider>
}

export function useSiteState(): SiteState {
  const ctx = useContext(SiteStateContext)
  if (!ctx) throw new Error('useSiteState must be used within SiteStateProvider')
  return ctx
}
