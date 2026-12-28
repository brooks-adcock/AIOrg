# Aurora PITR restore drills

Last updated: 2026-12-28. Cadence: **quarterly**, and after any change to the restore path.

## Runbook

1. **Schedule** — Pick a maintenance window; notify engineering. Do not redirect production Lambda Data API ARNs.
2. **Restore** — In account `371544405947`, `us-east-1`, restore the production Aurora cluster to a **new** throwaway cluster using PITR (timestamp ≤ 5 minutes before drill start). Tag `Project=aiorg`, `Purpose=pitr-drill`.
3. **Enable Data API** — Confirm `EnableHttpEndpoint` on the throwaway cluster (match prod posture).
4. **Verify read** — Using RDS Data API (or admin path documented for drills), `SELECT` one known **non-secret** row (for example a fixed config flag or migration version from `schema_migrations`). Record success/failure.
5. **Delete** — Delete the throwaway cluster the same day after logging results.
6. **Incident** — If verification fails, open an incident per `docs/devops_plan.md` section 9.4.

## Drill log

| Drill date (UTC) | Operator | PITR restore timestamp (UTC) | Throwaway cluster id | Verification | Cluster deleted (Y/N) | Notes |
|---|---|---|---|---|---|---|
| _(first drill pending)_ | | | | | | |