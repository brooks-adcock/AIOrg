# Risk register

Last updated: 2026-12-28. Review cadence: quarterly or after material architecture change.

| ID | Risk | Owner | Treatment | Control |
|---|---|---|---|---|
| R1 | Shared AWS account blast radius (371544405947) affects Ception Labs and AIOrg | Engineering lead | Mitigate | `Project=aiorg` ABAC, separate IAM roles, deny AIOrg automation from touching `ceptionlabs-*` resources, supervisor-only IAM policy edits |
| R2 | Abuse of public embed, webhooks, or MCP/OAuth surfaces | Engineering lead | Mitigate | API Gateway throttles, Postgres-backed embed limits, signed Stripe/Tavus webhooks, `ALLOW_UNSIGNED_WEBHOOKS=0` in prod, structured security audit log |
| R3 | Tenant/customer data sent to subprocessors (Langfuse, Tavus, Auth0, Stripe) | Engineering lead | Mitigate | Vendor DPA records, US Langfuse region pin, tenant purge API, least-privilege connector secrets |
| R4 | Secret leakage via git, CI logs, or misconfigured buckets | Engineering lead | Mitigate | No secrets in git; GitHub OIDC without static keys; private S3 + OAC; redacted security audit logger; Dashlane → Secrets Manager sync (human/SSO only) |
| R5 | Failed backup/restore (Aurora PITR) | Engineering lead | Mitigate | 7-day PITR, deletion protection, quarterly restore drills (`docs/compliance/pitr_restore_drills.md`) |
| R6 | Supply-chain compromise (dependencies, Actions) | Engineering lead | Mitigate | SHA-pinned Actions, Dependabot, `pip-audit` / `npm audit` in CI, branch protection on `main` |
| R7 | Rolling deploy breaks mixed version `N-1` / `N` clients | Engineering lead | Mitigate | Expand-only migrations, `/v1` API contract rules in CI, Lambda alias linear shift with alarm rollback, 4-stage SPA asset swap |
| R8 | Unauthorized prod access (SSO, GitHub, Auth0 admin) | Engineering lead | Mitigate | Quarterly access reviews (section 9.3), `main`-only OIDC trust, Auth0 Organizations + backoffice staff allowlist |