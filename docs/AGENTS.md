# Docs

Everything an agent needs to build the code lives here. Read this directory before writing code.

The tree can get large. Dispatch a task-focused subagent to read `prd/`, `architecture/`, `changes/`, and `decisions.md`, and to write a distillation relevant to the task. That subagent reads those sources, not an existing distillation. Later agents read the distillation instead of the full tree. They still read `decisions.md` and do not revisit those decisions.

A change's distillation is `docs/changes/<change>/distillation.md`. Commit it with the change.

Anything else goes in one file, `tmp_distillation/distillation.md`. Delete anything else in that directory before writing, overwrite the previous file, and do not commit it. 

- `prd/` is business-level reasoning: what to build and why.
- `architecture/` is how it is built.
- `changes/` holds one directory per change. The change skill defines how those records work; read that skill for the workflow.
- `decisions.md` records major directional decisions later agents must not revisit. Keep each entry succinct:

```
Decision:
Background/Problem:
Decision Reason:
```
