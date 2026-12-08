# Testing Plan

**Branch:** `brooks_adcock_26_11_18_import_skills`
**Created:** `2026-11-18`

## New Tests to Write

| Test File | Test Name | Description |
|-----------|-----------|-------------|
| | | |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| | |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| Skills exist and name the template doc paths | Read both SKILL.md files |

## Edge Cases

- [ ] A re-entrant PRD session updates `docs/prd/prd.md` instead of creating `docs/prd.md`
- [ ] Groom refuses to place source outside `services/<service>/code/`

## Manual Testing Checklist

- [ ] `.cursor/skills/prd/SKILL.md` frontmatter name is `prd`
- [ ] `.cursor/skills/groom/SKILL.md` frontmatter name is `groom`
- [ ] Neither skill mentions `CLAUDE.md` or a root-level `ui/` component layout

## Test Commands

```bash
rg -n "docs/prd/prd.md|docs/architecture/architecture.md|services/<service>/code" .cursor/skills/prd/SKILL.md .cursor/skills/groom/SKILL.md
```
