---
name: design
description: >-
  Implements or changes UI by reading the task distillation, checking the
  repo's UI frameworks, then current UX practice and that framework's docs
  online. Pushes back when the ask is behind the modern standard, writes the
  change, and checks the code against official examples. Use when the user
  evokes design, or asks to implement or change UI design.
disable-model-invocation: true
---

# Design

Every step reads and updates the distillation. Do not design from memory of UX practice or framework APIs.

## Distillation

- On a change branch, use `docs/changes/<branch>/distillation.md`. Append a `## Design` section. Leave the rest of the file alone.
- Otherwise use `docs/tmp_distillation/distillation.md`. Delete anything else in that directory, overwrite this file, and do not commit it.
- Also read `docs/decisions.md`. Do not revisit those decisions.
- If the distillation is missing, follow `docs/AGENTS.md`: have a task subagent read `docs/prd/`, `docs/architecture/`, `docs/changes/`, and `docs/decisions.md`, and write the distillation before designing.

Record, in order, the ask, the frameworks, the UX sources, the framework application, the pushback (or that the ask matches), the files changed, and the example URLs the code was checked against.

## 1. Observe what I've asked you to do

Restate the UI outcome, the surface, and what must stay the same. Write that into the distillation before researching.

## 2. Observe the UI frameworks that we use

Find the UI service under `services/` that this change touches. Its directory name is whatever this repo uses. Read that service's `AGENTS.md`, its `code/package.json`, its `code/components.json` when present, and the components the change touches. Prefer primitives already in that service's `code/components/ui`. Note style, icons, and aliases from `components.json`. Do not add a library for something those primitives already cover.

## 3. Go online and see what general UX modern best practices are

Search the web for the interaction being built (pattern, accessibility, empty/error/loading states). Use current primary sources. Record the sources and the standard in the distillation.

## 4. Refine that knowledge with how that's applied in the current UI framework

Search the docs for the frameworks found in step 2 (shadcn, Base UI, Radix, Tailwind, Next.js, assistant-ui, and whatever else `package.json` actually depends on). Record how this codebase should express the standard: which component, which composition, which tokens in `app/globals.css`.

## 5. If what I'm asking is NOT the most modern thing, push back

Compare the ask to steps 3 and 4.

If the ask matches, say so in one sentence and continue.

If it does not, stop. Do not write code in that turn. Tell me the most modern standard approach, why it fits this framework, and what I asked for that diverges. Ask whether to build the standard or keep my ask. Continue only after I choose. Record the choice in the distillation.

## 6. Write the UI change

Match the surrounding components and the tokens already in `app/globals.css`. After the change, verify the affected flow in the browser: the interaction, shared routes, and the empty and error states the change touches.

## 7. Check the code against online code examples

Fetch the official example for each primitive you used. Compare structure, accessibility, and composition. Fix drift before finishing. Record the URLs in the distillation.
