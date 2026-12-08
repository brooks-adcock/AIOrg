# Decision Log

**Branch:** `brooks_adcock_26_11_18_import_skills`
**Created:** `2026-11-18`

## Context

The template has empty `docs/prd` and `docs/architecture` directories. The dotfiles repo treats its Claude commands as skills. The two that fill those directories are `prd` and `groom`.

## Decisions Made

- Copied `prd` and `groom`, not the rest of the pipeline.
- Wrote them as Cursor skills under `.cursor/skills/`.
- Pointed output at `docs/prd/prd.md`, `docs/architecture/architecture.md`, `docs/architecture/plan.md`, and `docs/architecture/decisions.md`.
- Replaced `CLAUDE.md` with the root `.AGENTS`.
- Rewrote groom's monorepo layout so new files go under `services/<service>/code/`.
- Started the daily branch from `main` because this repo has no `develop` branch.

## Assumptions

- `prd` and `groom` are the two skills wanted, because they match the doc directories already created.

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| Which base branch? | `main`. There is no `develop`. |

## References

- `~/Documents/Projects_OLD/dotfiles/claude/commands/prd.md`
- `~/Documents/Projects_OLD/dotfiles/claude/commands/groom.md`
