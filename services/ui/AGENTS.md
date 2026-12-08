# UI

React 19 + Vite 8 SPA on port 3000. TypeScript 7 (`tsgo`). Application source
lives in `code/`. Builds to static assets for S3 + CloudFront.

**Before writing or changing UI, read `docs/architecture/ui_framework.md`** —
the authoritative guide to the stack, tokens, and patterns. Summary:

- **Styling:** Tailwind v4 + shadcn/ui (Radix), icons `lucide-react`. Tokens
  are defined in `code/src/index.css`; use them, never raw colors or arbitrary
  Tailwind values. `npm run lint` enforces this via `scripts/check-tokens.mjs`.
- **Components:** shadcn primitives are vendored in `code/src/components/ui`
  (config: `code/components.json`). Prefer them; add more with
  `npx shadcn@latest add <name>`.
- **Graph canvas:** `@xyflow/react`. Canonical node/canvas patterns live in
  `code/src/components/graph/`.
- **State/theme:** `@tanstack/react-query` and `next-themes` (dark-first),
  composed in `code/src/components/providers.tsx`.
- **Imports:** use the `@/…` alias for `code/src/…`.

Verify with `npm run lint` and `npm run build` from `code/`.
