import { ThemeProvider as NextThemesProvider } from 'next-themes'
import type { ComponentProps } from 'react'

/**
 * App theme provider. Dark-first: AIOrg is a dense data/graph tool.
 * Toggling adds/removes `.dark` on <html>, which flips the token values
 * defined in src/index.css. Components never read the theme directly —
 * they consume tokens, so both themes stay correct for free.
 */
export function ThemeProvider({ children, ...props }: ComponentProps<typeof NextThemesProvider>) {
  return (
    <NextThemesProvider
      attribute="class"
      defaultTheme="dark"
      enableSystem
      disableTransitionOnChange
      {...props}
    >
      {children}
    </NextThemesProvider>
  )
}
