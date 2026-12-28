# DevOps plan

Status: policy-complete draft, 2026-12-24. Grounded in AIOrg and `brooks-adcock/CeptionLabsOperational`. This branch (`2026-12-24_devop`) is for authoring and iterating this plan only. Do not implement code or infrastructure here. Architectural and policy decisions are settled. Remaining inputs are the external prerequisites in section 11.

Settled in `docs/decisions.md`: React/Vite SPA on S3 + CloudFront; Python Lambda + SQS + EventBridge; Aurora PostgreSQL 17 Serverless v2 (`MinCapacity=0`); MinIO locally; AWS CDK (Python) in `devops/prod/`; FastAPI + Mangum/API Gateway; Auth0 later; Bedrock Converse + Langfuse; agent nodes as buckets of parallel nodelets.

Settled from the user and the Ception Labs reference: production account `371544405947`, region `us-east-1`, coexisting with existing `ceptionlabs.ai` resources; IAM supervisor / provisioner / deployer split; high devops bar; near-zero idle cost.

Settled three-subdomain topology (user confirmed 2026-12-24):

- `aiorg.ceptionlabs.ai` → `services/website` (CloudFront + S3)
- `app.aiorg.ceptionlabs.ai` → `services/ui` (CloudFront + S3)
- `api.aiorg.ceptionlabs.ai` → `services/api` (API Gateway HTTP API + FastAPI/Mangum Lambda)

Release rule (user, 2026-12-24): a push or merge to `main` goes live. Section 7 is that pipeline.

Settled SOC 2 choices (user, 2026-12-24):
- Public endpoint protection: API Gateway route throttling plus Postgres-backed `/v1/embed` limits. No AWS WAF in this cut, so idle WAF cost stays $0.
- Log retention: 90 days for CloudWatch and access logs; 365 days for security/CloudTrail audit logs.
- CloudTrail: during one-time human bootstrap, verify account `371544405947` and enable a single multi-region trail if none exists.

Settled tenant deletion (user, 2026-12-24): first-class private API. Flag a tenant for deletion (`purge_scheduled_at` default +30 days), then purge on schedule or immediately with an explicit override. Details in section 9.5.

Settled DSAR readiness (user, 2026-12-24): individual user and CRM contact deletion and export will be a first-class API feature, designed later, alongside the tenant deletion/purge private API. Details in section 9.6.

Settled remaining policy (user, 2026-12-24):
- GitHub OIDC on `main` assumes `aiorg-provisioner` (`cdk deploy`) and `aiorg-deployer`. `aiorg-provisioning-supervisor` stays human-only.
- Alerts: SNS email on `aiorg-prod-alerts`. No Slack on day one. Monthly `Project=aiorg` AWS Budget is $50, with alerts at 50%, 80%, and 100%.
- Aurora PITR retention is 7 days. Approved subprocessors: Langfuse Cloud, Tavus, and Auth0.

Settled $0 day-0 certification notes (user, 2026-12-24). HIPAA is out of scope. These are plan notes, not certificates. All of them live in section 13.
- ISO/IEC 27001: application security audit log; GitHub `main` branch protection and Dependabot; Aurora PITR restore drills; ISMS scope, asset inventory, risk register, and vendor DPA records.
- ISO/IEC 42001: Langfuse prompt/model versioning, trace-to-prompt linking, and Datasets/Evals once wired in `llm.py`, plus Postgres `agent_versions`.
- GDPR / CCPA / ISO 27701: first-class individual user/contact deletion and export API (design later); pinned `LANGFUSE_HOST` US region; Langfuse trace retention; 7-day Aurora PITR expiry window.

Architectural and policy decisions are settled. The only remaining inputs are external config and credentials in section 11.

Deploy pattern: **rolling deployment** with **Lambda alias traffic shifting** (canary or linear). Frontends use a 4-stage atomic asset swap. Schema uses expand/contract so version `N-1` and version `N` can run together. HTTP APIs and queue envelopes stay versioned so those two versions interoperate.

---

## 1. Topology

Account `371544405947`, region `us-east-1`. One CDK stack in `devops/prod/` (`AIOrgProdStack`). Tag every AIOrg resource `Project=aiorg`. Do not reuse or modify `ceptionlabs-*` website resources except to add DNS records in the existing hosted zone.

```
Internet
  |
  |  Route 53 hosted zone ceptionlabs.ai  (Z0411450L3O9VYZQHN6J)
  |
  +-- ceptionlabs.ai / www.ceptionlabs.ai
  |     existing Ception Labs CloudFront + S3     [do not disturb]
  |
  +-- aiorg.ceptionlabs.ai
  |     CloudFront (OAC) --> S3  aiorg-website-prod-371544405947
  |     services/website static build
  |     embed JS calls api.aiorg.ceptionlabs.ai
  |
  +-- app.aiorg.ceptionlabs.ai
  |     CloudFront (OAC) --> S3  aiorg-ui-prod-371544405947
  |     services/ui static build
  |     browser calls api.aiorg.ceptionlabs.ai
  |
  +-- api.aiorg.ceptionlabs.ai
        API Gateway HTTP API
          --> API Lambda (FastAPI + Mangum, services/api)
                |-- RDS Data API HTTPS --> Aurora PG 17 Serverless v2
                |-- S3 blobs
                |-- Secrets Manager aiorg/prod/*
                |-- Bedrock Converse (co-edit / models)
                |-- SQS AgentRunsQueue  (enqueue ready runs)

EventBridge Scheduler (or 1-minute dispatcher Lambda)
  --> claim due pending agent_runs in Postgres (Data API)
  --> SQS AgentRunsQueue  (+ DLQ AgentRunsDlq)

SQS AgentRunsQueue
  --> Worker Lambda (shared aiorg executor, services/worker handler)
        |-- fan-out 1..N nodelet messages for collection bursts
        |-- RDS Data API
        |-- S3 blobs
        |-- Secrets Manager (connector creds)
        |-- Bedrock Converse
        |-- commit versions, mark downstream wave pending

Aurora cluster sits in an isolated VPC, 0 NAT gateways, 0 public endpoints.
API Lambda, Worker Lambda, and dispatcher Lambda run outside that VPC.
No idle ECS/EC2 workers. Compute is $0 when no requests and no queue messages.
```

### 1.1 Domains, DNS, CloudFront, S3

| Host | Role | Origin |
|---|---|---|
| `ceptionlabs.ai` | Company marketing site | Existing Ception Labs distribution |
| `www.ceptionlabs.ai` | 301 to apex | Same distribution, edge function |
| `aiorg.ceptionlabs.ai` | AIOrg product marketing site (`services/website`) | New CloudFront + private S3 |
| `app.aiorg.ceptionlabs.ai` | Graph editor (`services/ui`) | New CloudFront + private S3 |
| `backoffice.aiorg.ceptionlabs.ai` | Ception Labs control plane (`services/backoffice`) | New CloudFront + private S3 (prod); local dev `:3002` |
| `api.aiorg.ceptionlabs.ai` | Control plane (`services/api`) | API Gateway custom domain |

DNS: Route 53 Alias `A`/`AAAA` in zone `Z0411450L3O9VYZQHN6J`. ACM certificates in `us-east-1` (required for CloudFront; same region as the API). One AIOrg cert can cover `aiorg.ceptionlabs.ai`, `app.aiorg.ceptionlabs.ai`, and `api.aiorg.ceptionlabs.ai`. Do not add those names to the existing `ceptionlabs.ai` apex cert.

Static hosting (website and UI), matching the Ception Labs bar:

- Private buckets, Block Public Access all on, SSE-S3, OAC only, TLS-only bucket policy.
- CloudFront HTTPS redirect, minimum TLS 1.2 (`TLSv1.2_2021`), `http2and3`, security headers policy (HSTS, CSP, `nosniff`, `DENY`, Referrer-Policy, Permissions-Policy).
- SPA routing via CloudFront Function on extensionless URIs. Missing `.js`/`.css` return real 404. Do not map distribution-wide 403/404 to `200 /index.html`.
- Hashed `assets/` cached immutable; `index.html` revalidated. Invalidate only when files change.

`PUBLIC_API_BASE_URL=https://api.aiorg.ceptionlabs.ai`. UI and website builds set `VITE_API_BASE_URL` to that value. API CORS allows `https://aiorg.ceptionlabs.ai` and `https://app.aiorg.ceptionlabs.ai`. Tavus webhooks target `PUBLIC_API_BASE_URL`.

### 1.2 API Gateway + API Lambda

- HTTP API → one Python 3.12 Lambda running the existing FastAPI app through Mangum.
- No always-on uvicorn process in AWS. Local stays uvicorn on `:8888`.
- Lambda is not attached to the Aurora VPC. Outbound HTTPS to Data API, S3, Secrets Manager, Bedrock, Auth0 JWKS, Tavus, Langfuse.
- API Gateway integrates with the API Lambda alias `live`, never `$LATEST`.
- Auth: `AUTH_MODE=auth0` in prod. Fail closed if `dev_bypass`.
- Secrets vault: `SECRET_BACKEND=aws_secrets_manager`, prefix `aiorg/prod`.
- Embed routes stay on the same API (`/v1/embed`, `/embed` static helper as today).
- Public-route protection (settled): API Gateway HTTP API account/stage throttle plus route-level throttle on `/v1/embed/*` and `/v1/webhooks/tavus`. `/v1/embed` also uses a Postgres-backed limiter keyed by surface and client IP, using `agent_surfaces.rate_limit_config`. The current in-memory token bucket is not enough on Lambda. No AWS WAF in this cut.

### 1.3 SQS / EventBridge + Worker Lambda (horizontal node fan-out)

Postgres remains the wave source of truth (`agent_runs`, diamond joins, `max_concurrent_runs`, debounce).

1. A commit marks downstream `agent_runs` `pending` with `run_after`.
2. EventBridge Scheduler (or a small dispatcher Lambda on a 1-minute schedule) claims due runs with the existing `SKIP LOCKED` query and sends one SQS message per parent run.
3. Worker Lambda executes the shared handler in `services/api/code/aiorg/`. The SQS event-source mapping targets the Worker alias `live`, never `$LATEST`. Timeout ≤ 15 minutes. Queue visibility 16 minutes. DLQ after 3 receives (already in the CDK stack).
4. If the node’s bucket has many collection items, the parent run enqueues 1..N nodelet messages. Nodelets run as concurrent Worker Lambda invocations, capped by `tenants.max_concurrent_runs` (default 5) and Lambda reserved concurrency.
5. Parent `agent_runs` completes only when its nodelets finish, then downstream waves unlock.
6. Empty queue ⇒ zero Worker Lambdas. No long-running poller in AWS. Local keeps the Postgres poll + thread pool.
7. The same EventBridge cadence also sweeps tenants whose `purge_scheduled_at` is due and enqueues an idempotent purge job (section 9.5).

`skipped_noop` and debounce keep token spend down. Failed runs go to the DLQ and mark descendants `blocked_upstream`.

### 1.4 Bedrock

- Prod `LLM_BACKEND=bedrock`. API Lambda (co-edit, `/v1/models`) and Worker Lambda (nodelets) call `bedrock-runtime` Converse with the Lambda role. No Anthropic/Gemini API keys for prod model calls.
- Inference profiles: `us.anthropic.claude-sonnet-4-6`, `us.anthropic.claude-opus-4-6`. Enable those in this account.
- Gemini stays local-only until Bedrock IDs are mapped.
- Langfuse receives traces when keys are configured. Tenant prompts stay in Postgres. Agent Supervisor system prompt stays in Langfuse.

### 1.5 Aurora Serverless v2, Data API, zero-NAT

- Aurora PostgreSQL 17 Serverless v2, `MinCapacity=0`, 5-minute auto-pause, `pgvector`, storage encrypted, Data API on. Matches the stack already in `devops/prod/cdk/stacks/aiorg_stack.py`.
- Cluster in isolated subnets, 0 NAT gateways, no public accessibility.
- Lambdas talk to Aurora only through the RDS Data API (HTTPS, IAM). Application `aiorg/db.py` must grow a Data API path; TCP `DATABASE_URL` from a non-VPC Lambda cannot reach this cluster and would force a NAT Gateway (~$32/month) or a public DB.
- Admin secret stays in Secrets Manager (CDK-generated `aiorg_admin`). Runtime uses Data API + secret ARN, not a public TCP URL.
- No RDS Proxy in the first cut. Revisit only if Data API throughput becomes the limit.
- Idle cost: paused ACU + storage. No NAT hourly charge.

### 1.6 S3 artifact storage

| Bucket (plan names) | Contents |
|---|---|
| `aiorg-website-prod-371544405947` | `services/website` build |
| `aiorg-ui-prod-371544405947` | `services/ui` build |
| `aiorg-blobs-prod-371544405947` | Context blobs `<tenant_id>/blobs/<sha256>.zst` (existing CDK blob bucket, named stably) |
| `aiorg-logs-prod-371544405947` | CloudFront access logs, 90-day expiry |
| Account CloudTrail bucket (human bootstrap; not an AIOrg app bucket) | Multi-region CloudTrail logs, 365-day retention |

Blob writes stay content-addressed and idempotent. Local parity remains MinIO.

### 1.7 IAM boundaries in the shared account

Human and CI roles (AIOrg-specific names; do not reuse `ceptionlabs-*`):

| Role | Assumed by | Boundary |
|---|---|---|
| `aiorg-provisioning-supervisor` | SSO `AWSReservedSSO_*` only. GitHub cannot assume it. | `Get/Put/ListRolePolicy` on provisioner and deployer only. Deny boundary/trust/attach. No infra. |
| `aiorg-provisioner` | SSO locally; GitHub OIDC `repo:brooks-adcock/AIOrg:ref:refs/heads/main` | `cdk deploy` for `Project=aiorg` resources, including DNS, ACM, alarms, and Lambda configuration. Deny public-access weakening and IAM escalation beyond the committed runtime roles. |
| `aiorg-deployer` | SSO locally; GitHub OIDC `repo:brooks-adcock/AIOrg:ref:refs/heads/main` | After migrate: publish immutable Lambda versions, shift `:live` aliases (CodeDeploy), publish website/UI objects, invalidate `/index.html`, run smoke. No IAM, no DNS, no `cdk deploy`, no Ception Labs resources. |

Runtime roles (assumed by Lambda, not by humans):

| Role | Used by | Allows |
|---|---|---|
| `aiorg-api-lambda` | API Lambda | Data API on the AIOrg cluster, blob bucket prefix, Secrets Manager `aiorg/prod/*`, Bedrock invoke on the two Claude profiles, SQS send to the run queue |
| `aiorg-worker-lambda` | Worker + dispatcher Lambdas | Same data plane, plus SQS receive/delete on the run queue and DLQ send |
| `aiorg-scheduler` | EventBridge Scheduler | Invoke dispatcher / send to the run queue only |

Trust: humans via SSO `AWSReservedSSO_*`; GitHub OIDC only for provisioner and deployer, `aud=sts.amazonaws.com`, `sub` pinned to `main`. Supervisor trust stays SSO-only. Deny AIOrg role chaining. No long-lived IAM user keys. No GitHub static AWS secrets. GitHub never runs Dashlane.

Runtime Agent Supervisor is unrelated: it is the `agent-supervisor` graph node, not an IAM role.

---

## 2. Account coexistence

Already in `371544405947`: Ception Labs buckets, CloudFront `E16T2TCG043C20`, apex ACM cert, `ceptionlabs-*` roles, GitHub OIDC provider, hosted zone above.

AIOrg adds its own buckets, distributions, cert, Lambdas, Aurora, SQS, and roles. Shared: account, region, hosted zone, OIDC provider, and one account-level multi-region CloudTrail. Do not create a second trail if bootstrap finds one. CDK bootstrap for AIOrg in this account is unverified. CloudTrail existence in the live account is unverified until human bootstrap.

---

## 3. What exists today vs this topology

Local Compose already splits website `:3001`, customer UI `:3000`, Ception Labs backoffice `:3002` (`services/backoffice`, `BACKOFFICE_PORT=3002`), API `:8888`, worker, Postgres, MinIO. `devops/local/.env` carries Stripe Dashlane refs (`STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET`) and `BACKOFFICE_STAFF_ALLOWLIST`; edge **`BACKOFFICE_ALLOWED_CIDRS`** allowlisting remains a future todo.

CDK today: blob bucket, one UI bucket + CloudFront (no custom domain, 403/404→`index.html`), isolated VPC, Aurora + Data API, SQS + DLQ. Missing: website distribution, custom domains, API/Worker/dispatcher Lambdas, API Gateway, EventBridge, Bedrock IAM, Data API client, Mangum, Auth0, nodelet fan-out.

`deploy.sh` today: resolve env, `cdk deploy`. It does not build or publish the two SPAs.

---

## 4. Devops bar and cost (apply to this topology)

- Deploy command: `./devops/prod/deploy.sh` — resolve `dl://` refs, `npm ci` + build website and UI, CDK deploy, publish assets, record outputs.
- Supervisor widens provisioner/deployer policies; routine deploys never use account admin.
- `--dry-run` and post-provision verify. Path-filtered GitHub Actions on `main` with OIDC.
- Near-$0 idle: CloudFront + S3, Lambda, SQS, Aurora min 0, Data API, no NAT, no idle workers, no AWS WAF. Variable cost is Bedrock tokens, capped per tenant. Public abuse control is API Gateway throttling plus Postgres-backed `/v1/embed` limits.

---

## 5. Build order (not started)

1. Fill non-secret prod config: `AWS_ACCOUNT_ID=371544405947`, `PUBLIC_API_BASE_URL=https://api.aiorg.ceptionlabs.ai`, CORS origins for the two SPA hosts.
2. Bootstrap AIOrg IAM roles and OIDC trust. Leave `ceptionlabs-*` roles unchanged. Bootstrap CDK in the account if it is not already. Verify account CloudTrail; enable one multi-region trail if missing.
3. Extend CDK to the topology in section 1.
4. App: Mangum, Data API DB path, SQS worker + nodelet fan-out, Auth0 JWKS, prod CORS, Postgres-backed `/v1/embed` limiter, private tenant flag/restore/purge API, schema migrate via one-shot Data API Lambda. Individual user/contact deletion and export API is a later design (section 9.6).
5. Complete `deploy.sh`; add verify; add PR checks, Dependabot, `main` branch protection, and main-branch OIDC deploy (section 7).
6. Add CloudWatch alarms, SNS email alerts, the $50 `Project=aiorg` budget, 7-day Aurora PITR, backups, the application security audit log, and the verify audit (sections 8–9 and 13).
7. Enable Bedrock model access; smoke the three AIOrg hosts, one Bedrock run, idle queue at zero.
8. Write the ISMS scope, asset inventory, risk register, and vendor DPA records. Run the first Aurora PITR restore drill and record it (section 13).

This branch only iterates the plan. Implementation happens later, on another branch. A live authenticated prod cut still needs the Auth0 tenant values, Dashlane refs, and SNS alert email in section 11.

---

## 6. How to read the rest of this plan

CI/CD and release flow: section 7. Monitoring, observability, and alerting: section 8. Security, backups, and disaster recovery: section 9. Auth0 bootstrap, Enterprise SSO, and SOC 2 readiness: section 10. External prerequisites: section 11. Doc mismatches: section 12. Day-0 certification notes (ISO 27001, ISO 42001, GDPR/CCPA/ISO 27701): section 13.

---

## 7. CI/CD and release flow

Rule: **push to `main` goes live.** A merge that lands on `main` runs `.github/workflows/deploy.yml` and publishes whatever that commit contains: CDK infra, schema, Lambdas, UI, and website. Humans do not run a second deploy for a normal release.

The cutover pattern is a **rolling deployment**. Lambda has no long-lived hosts to replace one by one; the equivalent is immutable versions plus a `:live` alias, with optional CodeDeploy canary/linear shift. In-flight API requests and worker nodelets finish on version `N-1`. New traffic moves to version `N`.

AIOrg has no `.github/` workflows today. Ception Labs deploys the static site on `push` to `main` with OIDC and leaves provision as a human step, because that site’s infra rarely changes. AIOrg keeps the Ception Labs CI bar (SHA-pinned actions, OIDC, no static AWS keys, serialized prod deploys) and adds PR checks. Unlike the website, AIOrg `cdk deploy` is part of going live, so GitHub OIDC on `main` assumes `aiorg-provisioner` and `aiorg-deployer`. `aiorg-provisioning-supervisor` stays human-only.

### 7.0 What “goes live” means

After a successful `deploy.yml` run on `main`:

- `https://aiorg.ceptionlabs.ai` serves that commit’s website build
- `https://app.aiorg.ceptionlabs.ai` serves that commit’s UI build
- `https://api.aiorg.ceptionlabs.ai` runs that commit’s API Lambda `:live` alias, against the migrated schema
- Worker, dispatcher, and migrate Lambdas run that commit’s code on their `:live` aliases
- CDK resources in `devops/prod/` match that commit

A failed step stops the pipeline. Production stays on the last successful release, except schema, which is forward-only.

One-time setup is still human: IAM bootstrap, CDK bootstrap, CloudTrail verify/enable, first secret sync from Dashlane into Secrets Manager. After that, routine releases are the `main` workflow. CloudTrail stays out of the AIOrg `cdk deploy` path because it is account-wide and Ception Labs provisioner is denied `cloudtrail:*`.

### 7.1 What exists to run in CI

| Surface | Commands that already exist |
|---|---|
| `services/ui` | `npm ci`, `npm run lint` (`oxlint` + `scripts/check-tokens.mjs`), `npm run build` (`tsc -b && vite build`). Playwright e2e exists (`npm run test:e2e`) and needs a running stack. |
| `services/website` | `npm ci`, `npm run build`. No lint script. |
| `services/api` | `pytest` under `services/api/code/tests/` (graph, CRM, LLM runtime, secrets, seed, usage meter, and related). Tests expect local Postgres and `AUTH_MODE=dev_bypass`. |
| `services/worker` | Thin poll loop over shared `aiorg` code. No separate worker test suite. |
| `devops/prod/cdk` | `cdk synth` / `cdk diff`. `deploy.sh` currently only `cdk deploy`. |
| Schema | Numbered SQL in `services/db/migrations/` (`001`–`013`, including `011_usage_and_billing.sql`, `012_backoffice_functions.sql`, and `013_auth0_and_tenant_onboarding.sql`). Local Compose applies them at initdb. Prod has no migrate path yet. |
| `services/backoffice` | `npm ci`, `npm run lint`, `npm run build` (same Tailwind/shadcn bar as `services/ui`). Playwright when wired. |

### 7.2 Pull requests (never deploy)

Workflow: `.github/workflows/pr-checks.yml`. Trigger: `pull_request` targeting `main`. Permissions: `contents: read` only. No `id-token`. No AWS role. Path filters so docs-only PRs skip heavy jobs.

Jobs:

1. **UI:** `npm ci` in `services/ui/code`, `npm run lint`, `npm run build`.
2. **Website:** `npm ci` in `services/website/code`, `npm run build`.
3. **API tests:** Postgres 17 + `pgvector`, apply `services/db/migrations/`, `pytest` in `services/api/code` with `LLM_BACKEND=local_deterministic`, `AUTH_MODE=dev_bypass`, `APP_ENV=local`. No Bedrock, no Dashlane, no AWS.
4. **CDK:** `cdk synth`. `cdk diff` is optional and must not deploy.
5. **Workflow lint:** every `uses:` is a 40-character SHA; no `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`.
6. **Supply chain:** `pip-audit` on API/worker/CDK requirements, `npm audit --omit=dev` (or equivalent) on UI and website lockfiles, secret scanning on the diff. Fail on high/critical findings unless a committed exception exists.

Required before merge: UI lint+build, website build, API tests, `cdk synth`, supply-chain scans. Playwright stays off the required gate until a CI stack is cheap and stable.

Settled GitHub controls (section 13):
- Branch protection on `main`: required status checks, no force-push, no direct push that skips the PR.
- Dependabot version updates for pip (`services/api`, `devops/prod/cdk`) and npm (`services/ui`, `services/website`).
- Dependabot is free. Do not add a paid scanner.

A PR never changes production.

### 7.3 Push to `main` (goes live)

Workflow: `.github/workflows/deploy.yml`.

```yaml
on:
  push:
    branches: [main]
    paths:
      - 'services/**'
      - 'devops/prod/**'
      - '.github/workflows/deploy.yml'
  workflow_dispatch:

permissions:
  contents: read
  id-token: write

concurrency:
  group: prod-deploy
  cancel-in-progress: false
```

Docs-only pushes to `main` do not deploy. `workflow_dispatch` re-runs the same pipeline. Actions are SHA-pinned. No Dashlane. No static AWS keys.

The workflow re-runs the PR checks on the `main` commit, then runs `./devops/prod/deploy.sh`. Branch protection should require the PR checks before merge; the deploy job still fails closed if those checks fail on `main`.

### 7.4 Who does what on a `main` deploy

| Step | Role | Human? |
|---|---|---|
| Widen provisioner/deployer inline policies after `AccessDenied` | `aiorg-provisioning-supervisor` | Yes, SSO only |
| First IAM/OIDC bootstrap, first CDK bootstrap, CloudTrail verify/enable, Dashlane → Secrets Manager sync | Admin via SSO | Yes |
| `cdk deploy --require-approval never` | `aiorg-provisioner` via GitHub OIDC | No |
| Forward migrate, publish Lambda versions, shift `:live`, SPA publish, smoke | `aiorg-deployer` via GitHub OIDC | No |

Settled: CI assuming `aiorg-provisioner` means a merge to `main` can change AWS resources in `Project=aiorg`. That is required for “push to `main` goes live.” The blast radius stays capped by the provisioner permissions boundary, `main`-only OIDC trust, and a human-only supervisor. GitHub still cannot edit IAM policies, trust, or boundaries. If `cdk deploy` hits `AccessDenied`, the workflow fails, prints the missing action, and waits for a human to update the committed policy and run the supervisor. It does not fall back to account admin.

Local `./devops/prod/deploy.sh` remains available over SSO and runs the same sequence. It is for break-glass and first bring-up, not the normal release path.

### 7.5 Zero-downtime rolling deploy

Names for the same idea:

| Name | What it means here |
|---|---|
| **Rolling deployment** | Replace capacity incrementally. Old work drains; new work starts on the new version. No maintenance window. |
| **Lambda alias traffic shifting** | API Gateway and SQS call `:live`. Deploy publishes immutable version `N` and moves `:live` from `N-1` to `N`. |
| **Canary / linear shift** | CodeDeploy moves a percentage of `:live` traffic to `N` over time (`Canary10Percent5Minutes` or `Linear10PercentEvery1Minute`) and rolls back if CloudWatch error alarms breach. |
| **Blue-green** | Two full environments. Not the plan default; alias shifting is enough for Lambda. |
| **Expand/contract** | Schema change that `N-1` and `N` can both use during the overlap. |
| **API / queue contract versioning** | HTTP paths and SQS envelopes carry an explicit version so `N-1` clients, Lambdas, and nodelets keep working while `N` rolls out. |
| **4-stage atomic asset swap** | Hashed SPA files first, then `index.html`, then invalidate `/index.html`. Old hashed chunks stay in S3. |

#### Lambda versions and `:live`

- API, Worker, dispatcher, and migrate functions publish immutable versions. `$LATEST` is never the invoke target.
- API Gateway integration URI uses `function:api:live`.
- SQS event-source mapping for the run queue uses `function:worker:live`.
- On deploy, publish version `N`. In-flight invokes keep running on the version that started them. Alias updates do not kill those executions.
- Worker drain window is the function timeout, **≤ 15 minutes** (architecture and section 1.3). During that window `N-1` nodelets and `N` nodelets may both run.
- Default traffic shift: CodeDeploy `Linear10PercentEvery1Minute` on the API and Worker `:live` aliases. `Canary10Percent5Minutes` is the alternate. An atomic alias flip is allowed for a first bring-up, then linear becomes the default.
- Automatic rollback: if API 5xx, Lambda error, or Worker error alarms breach during the shift, CodeDeploy returns `:live` to `N-1`.
- Keep at least versions `N` and `N-1`.

#### Database expand/contract

Migrate runs **before** any `:live` shift. During migrate and during the rolling window, version `N-1` is still serving.

- Migrations are forward-only and expand-only for that release: add tables/columns/indexes the new code needs; keep old columns readable and writable by `N-1`.
- Destructive contract (drop/rename) happens in a later release, after `N-1` is gone and no in-flight `N-1` nodelets remain.
- If migrate fails, do not publish version `N` and do not shift `:live`.

#### Frontend 4-stage atomic swap

For `services/ui` → `app.aiorg.ceptionlabs.ai` and `services/website` → `aiorg.ceptionlabs.ai`:

1. Upload new hashed `assets/*` with `Cache-Control: public, max-age=31536000, immutable`.
2. Upload `index.html` (and other root files) with `Cache-Control: public, max-age=0, must-revalidate` (`no-cache`).
3. Invalidate CloudFront `/index.html` (and `/` if needed). Do not require a full `/*` invalidation for hashed assets.
4. Keep previous hashed bundles in S3. Do not delete them in the same deploy. Clients mid-session still load lazy chunks from the previous build. Expire unused hashed objects later (for example after 30 days), not at cutover.

A browser that already has the old `index.html` keeps working until it reloads. A browser that fetches the new `index.html` finds the new hashed files already in S3.

#### API and queue contract versioning

Rolling deploy only works if `N-1` and `N` speak compatible contracts. During a linear/canary shift, an old SPA or embed can hit a new API Lambda, a new SPA can hit an old API Lambda, and a Worker on `N` can receive a message enqueued by `N-1` (or the reverse). Alias shifting without contract versioning still breaks those mixed pairs.

**HTTP**

- Control-plane, embed, and webhook routes live under a version prefix. Current prefix is `/v1/...`.
- `/healthz` stays at the root for load-balancer and smoke checks. `/v1/health` may remain as the versioned twin.
- Within `/v1`, changes are additive only: new optional fields, new routes, wider enums. Do not rename, remove, or change the meaning of an existing request or response field.
- A breaking request/response change requires a new prefix (`/v2/...`). Serve `/v1` and `/v2` together until every client has rolled forward: UI, website embed, Tavus webhooks, and any MCP caller.
- SPA and embed builds pin the API version they call. An old hashed UI bundle left in S3 continues to call `/v1` after a frontend deploy.
- CI fails a PR that adds an unversioned control-plane route or that makes a breaking `/v1` change without a `/v2` path.

**Current HTTP facts**

- `services/api` already mounts control-plane routes at `/v1/...` (`docs/architecture/api_contract.md`). Health is `/healthz` and `/v1/health`.
- `services/ui` calls `${VITE_API_BASE_URL}/v1/...`.
- `services/website` loads the unversioned static helper `/embed/aiorg-sdr.js`. That script then calls `/v1/embed/sessions` and `/v1/embed/sessions/{id}/complete`. Tavus callbacks use `/v1/webhooks/tavus`.
- Gap: `/embed` is an unversioned static path. Treat the JS URL as a published client contract: keep `/embed/aiorg-sdr.js` stable, or add a versioned embed path and leave the old URL until cached pages move. There is no CI rule yet that forbids unversioned API routes or breaking `/v1` edits. There is no `/v2` because nothing has required a break.

**SQS / EventBridge envelopes**

Production dispatch does not exist yet. The local worker claims `agent_runs` rows from Postgres and does not use a queue body. When SQS/EventBridge land, every message body is a JSON envelope:

```json
{
  "schema_version": 1,
  "kind": "agent_run",
  "tenant_id": "...",
  "agent_run_id": "...",
  "nodelet_id": null
}
```

- `schema_version` is required. Nodelets on `N-1` and `N` must accept every version that can still be in the queue or DLQ during the drain window (visibility 16 minutes, Worker timeout ≤ 15 minutes, DLQ retention 14 days).
- Additive envelope fields do not bump `schema_version`. A breaking envelope change bumps it. Consumers handle `schema_version` `N` and `N-1` until the queue and DLQ no longer hold the old shape.
- Unknown future versions fail closed to the DLQ. Do not guess.
- EventBridge dispatcher payloads use the same envelope rule.

Postgres remains the wave source of truth. The envelope only identifies the work; it does not replace `agent_runs`.

### 7.6 Deploy sequence on `main`

`deploy.sh` runs these steps in order. Each step must succeed before the next starts.

1. **Checks.** Same lint/build/test/`cdk synth` as the PR.
2. **Infra (`aiorg-provisioner`).** Assume provisioner with OIDC. Run `cdk deploy AIOrgProdStack --require-approval never`. Reconcile VPC, Aurora, SQS, API Gateway, Lambda configuration, aliases, event-source mappings, DNS, ACM, CloudFront, alarms, budgets, and CodeDeploy deployment groups. CDK must not move `:live` to new application code in this step.
3. **Schema (`aiorg-deployer`).** Invoke the migrate Lambda on its current `:live` (or a dedicated migrate version). Apply pending expand-only SQL over the RDS Data API. Record `schema_migrations`. Idempotent. Fail closed.
4. **Backend rolling shift (`aiorg-deployer`).** Publish immutable version `N` for API, Worker, dispatcher, and migrate. Start CodeDeploy linear (or canary) shift of each `:live` alias from `N-1` to `N`. In-flight API requests and nodelets finish on `N-1`. New API requests and SQS batches shift to `N`. Wait for the shift to complete or roll back.
5. **Frontends (`aiorg-deployer`).** Build UI and website with `VITE_API_BASE_URL=https://api.aiorg.ceptionlabs.ai`. Run the 4-stage atomic swap in section 7.5. Leave previous hashed assets in place.
6. **Verify.** `GET https://api.aiorg.ceptionlabs.ai/healthz` (also `/v1/health`) returns 200 on the new `:live`. Both SPA hosts return 200 with security headers. Missing `/assets/does-not-exist.js` returns 404. Optional infra verify: Data API on, NAT count 0, buckets private, event sources on `:live`.

If `cdk deploy` fails, CloudFormation rolls that stack update back. Later steps do not run. If migrate fails, `:live` stays on `N-1`. If the CodeDeploy shift alarms, `:live` returns to `N-1`. If SPA publish or smoke fails, restore the previous `index.html` from S3 versions, invalidate `/index.html`, and shift Lambda `:live` back to `N-1` if it already moved. Schema stays forward.

### 7.7 Secrets on a `main` deploy

GitHub Actions never talks to Dashlane and never stores secret values.

| Place | What lives there |
|---|---|
| Git | Non-secret config and `dl://` references in `devops/prod/.env`. Role ARNs / stack outputs. |
| Dashlane | Human source of truth for vendor keys (Tavus, Langfuse, Auth0, and the rest). |
| AWS Secrets Manager `aiorg/prod/...` | Runtime copies Lambdas read. Aurora admin secret is CDK-generated. |
| Lambda | IAM role + secret ARNs. Fetches secret values at runtime (or from env injected at provision from Secrets Manager, never from GitHub). |

When a secret changes: update Dashlane, then a human runs the local sync (`resolve_secrets.sh prod` → write Secrets Manager `aiorg/prod`). That sync is SSO, not GitHub. The next Lambda invocation reads the new value. A `main` deploy does not need the new secret unless the commit also changes code.

CI OIDC credentials can read only what the assumed role allows. Deployer may invoke migrate and publish code. It does not write Secrets Manager. Provisioner may pass secret ARNs into Lambda configuration during `cdk deploy`. Neither role prints secret values.

### 7.8 Rollback

| Layer | Rollback |
|---|---|
| Website / UI | Restore previous `index.html` from S3 versions. Hashed assets from both builds remain. Invalidate `/index.html`. |
| API / Worker Lambda | Point `:live` back to version `N-1`. CodeDeploy does this automatically on alarm. In-flight `N` invokes finish; new traffic returns to `N-1`. |
| Schema | No automatic down migration. Patch forward, or Aurora PITR if the migration cannot be repaired. |
| Infra | CloudFormation rollback on failed `cdk deploy`. Do not touch the Ception Labs stack. |

Automatic failure behavior is in section 7.6. A later `main` commit is the normal way to ship a fix.

---

## 8. Monitoring, observability, and alerting

Neither AIOrg nor Ception Labs currently defines CloudWatch alarms, SNS, AWS Budgets, or on-call routing. Ception Labs keeps 90-day access logs for audit. AIOrg needs runtime alarms because it has Lambdas, SQS, Aurora, and Bedrock spend.

### 8.1 Logs and metrics

- API, Worker, dispatcher, and migrate Lambdas emit JSON logs to CloudWatch Logs: `request_id`, `tenant_id`, `agent_id`, `agent_run_id`, `nodelet_id`, `langfuse_trace_id`, duration, error class. No secret values, no raw JWTs, no connector credentials.
- Log retention (settled): 90 days for CloudWatch Lambda logs and API Gateway access logs. 90 days for CloudFront access logs in `aiorg-logs-prod-371544405947`. 365 days for CloudTrail and other security audit logs.
- Application security audit log (settled, section 13): a dedicated CloudWatch log group `aiorg-prod-security-audit` with 365-day retention. Events: auth failures, RBAC changes, secret CRUD, tenant-admin actions, and the section 9.5 tenant purge event. Fields: timestamp, `tenant_id`, actor id, action, resource id, outcome, `request_id`. No secret values, no raw JWTs, no connector credentials, no prompt text.
- API Gateway HTTP API access logs on.
- CloudWatch metrics (default AWS metrics plus custom where needed): Lambda errors, throttles, duration, concurrent executions; SQS visible messages, age of oldest message, DLQ depth; API Gateway 4xx/5xx, latency; Aurora `ServerlessDatabaseCapacity`, CPU, connections, Data API; CloudFront 5xx; Bedrock invocation errors if the metric is available in-account.

Custom metrics (EMF or `PutMetricData` from Worker): `AgentRunFailed`, `AgentRunSkippedNoop`, `NodeletCount`, `TenantTokensUsed`. Tenant id as a dimension only if cardinality stays small in the POC.

### 8.2 Alarms

All alarms publish to one SNS topic `aiorg-prod-alerts`.

| Alarm | Condition (POC defaults) |
|---|---|
| DLQ depth | `AgentRunsDlq` `ApproximateNumberOfMessagesVisible` > 0 for 1 minute |
| Queue age | `AgentRunsQueue` `ApproximateAgeOfOldestMessage` > 10 minutes |
| API Lambda errors | Errors ≥ 1 in 5 minutes, or error rate > 5% over 5 minutes |
| Worker Lambda errors | Errors ≥ 1 in 5 minutes |
| Lambda throttles | Throttles ≥ 1 in 5 minutes on API or Worker |
| API 5xx | API Gateway 5xx ≥ 1 in 5 minutes |
| API latency | p99 latency > 5 seconds for 10 minutes |
| Aurora capacity | `ServerlessDatabaseCapacity` at max ACU (2) for 15 minutes |
| Aurora Data API | Data API 5xx / throttle if the metric is present; otherwise Lambda errors whose message is Data API |
| Migrate failure | Migrate Lambda Errors ≥ 1 |
| CloudFront 5xx | 5xx rate > 1% for 10 minutes on either AIOrg distribution |

OK actions notify recovery on the same topic. Missing data on idle Lambda/SQS is `notBreaching` so scale-to-zero does not page.

### 8.3 Langfuse and tenant cost attribution

- Langfuse is the trace sink (`agent_runs.langfuse_trace_id`) and System Prompt store. Tag traces with `tenant_id`, `agent_id`, `agent_version_id`, `agent_run_id`.
- Postgres `usage_events` + `billing_ledger_entries` + `tenants.token_balance` are the billing source of truth. Langfuse is not the invoice source.
- Shipped (`26_12_25_billing`): `UsageMeter.check_allowance` enforces `tenants.status = 'active'`, `token_balance > 0`, and `monthly_token_budget` when set (`402 Payment Required`); workers skip non-`active` tenants in `claim_ready_agent_runs`. Prod must still respect `tenants.max_concurrent_runs` before Bedrock invoke.
- CloudWatch dashboard `aiorg-prod`: API 5xx/latency, Lambda errors, queue depth/DLQ, Aurora ACU, Bedrock tokens if available, estimated charges.

Langfuse Cloud is an approved subprocessor and the default host. Traces emit when keys exist. Day-one prod should have keys; missing keys must not crash a run.

### 8.4 AWS cost guardrails

Account `371544405947` is shared with Ception Labs. Filter budgets and anomaly detection by tag `Project=aiorg` so website spend is not mixed in.

- AWS Budget `aiorg-prod-monthly`: $50/month for `Project=aiorg`. Alerts at 50%, 80%, 100%, and forecasted 100%.
- AWS Cost Anomaly Detection monitor on `Project=aiorg`.
- **Backoffice top-down insight (shipped `26_12_25_billing`):** `GET /v1/backoffice/overview` and `GET /v1/backoffice/aws-billing` call AWS Cost Explorer (and Budgets where configured) with filter **`Project=aiorg`**, surfacing service breakdown and the `$50` monthly budget bar alongside bottom-up metered COGS from `usage_events` / `provider_base_costs` in the Ception Labs `services/backoffice` SPA (`:3002` / `backoffice.aiorg.ceptionlabs.ai`). Requires IAM Cost Explorer read on the API Lambda role in prod; locally optional when AWS credentials are absent.
- Hard runtime caps: Worker reserved concurrency, `max_concurrent_runs` (default 5), debounce, `skipped_noop`, Aurora `MaxCapacity=2`, no NAT Gateway.
- Bedrock is the main variable cost. A tenant that hits `monthly_token_budget` or exhausts `token_balance` stops new metered work (`402`); in-flight runs finish unless cancelled by tenant lifecycle.

### 8.5 Alert routing

Settled: SNS `aiorg-prod-alerts` emails the operator. Slack is not required on day one.

The email address is still an external input (section 11). Until it is provided, provision the topic and alarms, and leave subscriptions empty rather than guessing an address. Page on: DLQ > 0, API 5xx, migrate failure, budget 100%. Email only: latency, Aurora at max ACU, budget 50/80.

---

## 9. Security, backups, and disaster recovery

### 9.1 Backups

| Store | Plan |
|---|---|
| Aurora | Automated backups + PITR. Retention 7 days (settled). `deletionProtection=true`. Removal policy `SNAPSHOT` (already in CDK). Storage encrypted. Manual snapshot before a risky migration. |
| SPA buckets (website, UI) | Enable versioning. Expire noncurrent versions after 30 days. Abort incomplete multipart uploads after 7 days. Matches Ception Labs rollback. Current AIOrg UI bucket is unversioned and `DESTROY`. |
| Blob bucket | Keep versioning off: objects are immutable and content-addressed by sha256. `RETAIN` on stack delete. Lifecycle: none in POC. |
| Logs bucket | CloudFront/access logs: 90-day expiry. Not a restore source. |
| CloudTrail bucket | 365-day retention. Versioning, Block Public Access, SSE. Account-level; created at human bootstrap if missing. |
| Secrets Manager | Aurora admin secret is CDK-generated. Connector secrets under `aiorg/prod/<tenant_id>/...`. |

RPO: Aurora PITR, typically minutes. SPA: last successful deploy plus S3 versions. Blobs: S3 durability; Postgres holds the sha256 pointer.

RTO: redeploy previous SHA + Lambda previous version for app faults. Aurora restore to a new cluster, then point Data API ARNs, for data loss. DNS TTLs are Alias records.

Settled restore drill (section 13): quarterly, and after any restore-path change, restore Aurora PITR to a throwaway cluster, verify Data API read of a known row, record timestamp/operator/result, then delete the throwaway cluster. Do not point production Data API ARNs at the drill cluster. The drill uses existing PITR. Temporary restore-cluster cost only; no standing extra infra.

### 9.2 Secret rotation

- No secret values in git, images, or GitHub.
- Dashlane holds human-managed vendor keys. A local SSO sync copies them into Secrets Manager `aiorg/prod`. Lambdas read Secrets Manager at runtime.
- GitHub Actions never resolves `dl://` refs and never receives secret values.
- Rotate Aurora admin secret on a schedule (Secrets Manager rotation Lambda) only after the Data API client uses the secret ARN, not a copied password.
- Connector secrets rotate through the Connection Secrets API (`PATCH /v1/secrets`), not by editing Lambda env.
- Auth0 client secrets and Langfuse keys rotate in Dashlane, then the local sync updates Secrets Manager. Deployer does not write secrets.

### 9.3 Least-privilege audit

- After every provision: read-only verify (Ception Labs `--verify` equivalent) of public access blocks, OAC, TLS, security headers, real asset 404s, Data API on, NAT count 0, Aurora not public, Lambda not in VPC, DLQ attached, alarm topic present, API Gateway throttles on public routes, CloudWatch/access-log retention 90 days.
- After human bootstrap: verify one multi-region CloudTrail is logging in `371544405947`, with 365-day retention on the trail bucket.
- IAM: permissions boundaries, `Project=aiorg` ABAC, deny role chaining, CloudTrail `SourceIdentity`. Quarterly (or after each IAM widen) diff live inline policies against committed JSON.
- GitHub: OIDC only, `main` only, no long-lived AWS keys.
- Prod fail-closed: reject `dev_bypass`, `local_vault`, non-Bedrock LLM.
- CORS allowlist is exactly `https://aiorg.ceptionlabs.ai` and `https://app.aiorg.ceptionlabs.ai`.

### 9.4 Incident workflow (POC)

1. Alarm fires to SNS.
2. Check CloudWatch dashboard, DLQ messages, Langfuse trace, `agent_runs` status.
3. If a bad deploy: shift Lambda `:live` back to `N-1` and restore the previous SPA `index.html`.
4. If a poison message: leave it in the DLQ, fix, replay by sending a new run (do not silently drop tenant work).
5. If cost spike: confirm Worker concurrency and tenant budgets; lower reserved concurrency if needed.

### 9.5 Tenant deletion and purge

Tenant offboarding is a first-class product operation, not a manual runbook. **Shipped (`26_12_25_billing`)** on the Ception Labs backoffice boundary: staff-only **`POST /v1/backoffice/tenants/{tenant_id}/flag-deletion`**, **`POST .../restore`**, and **`POST .../purge`** (each requires a mandatory `reason`, `backoffice_audit_log` row, and `aiorg-prod-security-audit` event). Customer tenant JWTs, embed keys, PATs/MCP tokens, and Stripe callers cannot invoke these routes (`require_backoffice_staff`, `aud: aiorg-backoffice`).

Schema migrations `011_usage_and_billing.sql` and `012_backoffice_functions.sql` add `tenants.status` (`active` | `flagged_for_deletion` | `purged`), `flagged_for_deletion_at`, `purge_scheduled_at`, and `purged_at`, plus `SECURITY DEFINER` helpers `backoffice_flag_tenant_for_deletion`, `backoffice_restore_tenant`, `backoffice_list_tenant_purge_artifacts`, and `backoffice_mark_tenant_purged`.

**Flag for deletion**

Backoffice flag sets `status = flagged_for_deletion` and `purge_scheduled_at` (default `now() + 30 days`). Immediately via DB + allowance gate:

- Block new metered work and tenant API traffic (`UsageMeter` rejects non-`active`); `claim_ready_agent_runs` requires `tenants.status = 'active'`.
- Cancel `pending` and `running` `agent_runs` (`status = cancelled`).
- Leave tenant data in place for restore before purge.

**Restore**

Backoffice restore clears flag timestamps and sets `status = active` only while still `flagged_for_deletion` (not after purge starts).

**Execute purge**

Same idempotent path for scheduled EventBridge sweep (still planned for prod) and immediate backoffice purge:

1. **`backoffice_list_tenant_purge_artifacts`** — enumerate blob `storage_uri`s and `secret_ref`s (`connector_connections`, `secret_vault_entries`).
2. Application layer deletes S3/MinIO objects under `<tenant_id>/` and removes vault secrets (local) / Secrets Manager prefixes (prod).
3. Best-effort delete external subprocessor traces where APIs allow (Langfuse, Tavus, Auth0 Organization); record vendors that cannot be deleted.
4. **`backoffice_mark_tenant_purged`** — delete tenant-owned Postgres rows, then tombstone the `tenants` row (`status = purged`, `purged_at`, zeroed balance, cleared payment metadata; **`stripe_customer_id` retained** for audit).
5. PII-free completion event in `backoffice_audit_log` and the 365-day security audit log.

Deleted tenant rows remain in Aurora PITR until the 7-day backup window expires.

### 9.6 Individual user and contact deletion/export (DSAR)

Individual user and CRM contact deletion and export is a first-class API feature, alongside the section 9.5 tenant deletion/purge private API. Design it later. This branch does not specify routes, payloads, or authz.

Day-0 intent, not a design:

- Cover Auth0/`rbac_group_members` users and `crm_contacts` (email, phone, and related context).
- Export returns that person's data. Deletion removes or irreversibly de-identifies structured rows for that person, then requests vendor deletion where the API allows it.
- Unstructured shared artifacts, such as call transcripts and context documents, may name other people. Individual deletion may require an LLM scan of those artifacts and replacement of the target user's name and identifiers with `REDACTED`. Do not delete the entire shared transcript or context artifact for one person's request.
- Tenant purge remains the whole-tenant path. Individual DSAR does not replace it.
- Write a PII-free 365-day security audit event for each completed export or deletion.

---

## 10. Auth0 bootstrap, Enterprise SSO, and SOC 2 readiness

### 10.0 Auth0 tenant bootstrap (shipped `26_12_27_auth0`)

Prod uses `AUTH_MODE=auth0` and `BACKOFFICE_AUTH_MODE=auth0` (`devops/prod/.env`). Local Compose keeps `AUTH_MODE=dev_bypass`, `BACKOFFICE_AUTH_MODE=dev_bypass`, and matching `VITE_*_AUTH_MODE=dev_bypass` in `devops/local/.env` for zero-click header dev switching; Auth0 env keys are declared in both files for SPA builds and Management API scripts.

**One-time Auth0 tenant setup:** `scripts/setup_auth0.py` (stdlib `urllib`, no secrets on stdout). Run after resolving management credentials:

```bash
eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_auth0.py
```

Requires resolved (non-`dl://`) `AUTH0_DOMAIN`, `AUTH0_MGMT_CLIENT_ID`, and `AUTH0_MGMT_CLIENT_SECRET`. Idempotently ensures:

| Auth0 resource | Identifier / name |
|---|---|
| Customer API resource server | audience `https://api.aiorg.ceptionlabs.ai` |
| Backoffice API resource server | audience `aiorg-backoffice` |
| Customer SPA | `AIOrg Customer Web` — callbacks/origins `https://app.aiorg.ceptionlabs.ai`, `http://localhost:3000`, `http://127.0.0.1:3000`; `initiate_login_uri` `https://app.aiorg.ceptionlabs.ai` |
| Backoffice SPA | `AIOrg Backoffice Web` — callbacks/origins `https://backoffice.aiorg.ceptionlabs.ai`, `http://localhost:3002`, `http://127.0.0.1:3002`; `initiate_login_uri` `https://backoffice.aiorg.ceptionlabs.ai` |
| Post-Login Action | `aiorg-enrich-token-claims` — namespaced claims under `https://aiorg.ceptionlabs.ai/` (`email`, `email_verified`, `name`, `groups`) on access tokens (`sub` and `org_id` remain native Auth0 claims) |
| Database connection | `Username-Password-Authentication` — `options.disable_signup = true` (EA: no public DB signups); enabled on both SPA clients |
| Dogfood Organization | slug `dogfood`, display name `AIOrg Dogfood`; enables the DB connection on the org |

When `ADMIN_DATABASE_URL` or `DATABASE_URL` is reachable, the script updates `tenants.auth0_org_id` for `slug = 'dogfood'`. Prints a single JSON summary (`customer_spa_client_id`, `backoffice_spa_client_id`, `dogfood_auth0_org_id`, …); never prints credentials or tokens.

**Runtime env (`devops/local/.env` and `devops/prod/.env`):**

| Variable | Role |
|---|---|
| `AUTH0_DOMAIN`, `AUTH0_AUDIENCE` (`https://api.aiorg.ceptionlabs.ai`), `AUTH0_CLIENT_ID` | Customer API JWT verification (`aud`) and SPA (`VITE_AUTH0_*`) |
| `AUTH0_MGMT_CLIENT_ID`, `AUTH0_MGMT_CLIENT_SECRET` | Management API M2M (`aiorg/auth0_mgmt.py`, invitations, org lifecycle, signup policy sync) — `dl://` in prod |
| `BACKOFFICE_AUTH0_DOMAIN`, `BACKOFFICE_AUTH0_AUDIENCE` (`aiorg-backoffice`), `BACKOFFICE_AUTH0_CLIENT_ID` | Backoffice SPA + `aud: aiorg-backoffice` staff JWTs |
| `VITE_AUTH0_DOMAIN`, `VITE_AUTH0_CLIENT_ID`, `VITE_AUTH0_AUDIENCE`, `VITE_AUTH_MODE` | Customer SPA Auth0 React SDK |
| `VITE_BACKOFFICE_AUTH0_DOMAIN`, `VITE_BACKOFFICE_AUTH0_CLIENT_ID`, `VITE_BACKOFFICE_AUTH0_AUDIENCE`, `VITE_BACKOFFICE_AUTH_MODE` | Backoffice SPA |

Postgres holds the 1:1 tenant mapping (`tenants.auth0_org_id`, migration `013`) and RLS-isolated `tenant_users`, `tenant_invitations`, `tenant_sso_connections`. Self-serve signup is gated by `platform_billing_settings.allow_self_signup` (default `false`) and `default_starter_tokens` (default `1000000.00`).

**Enterprise SSO (tenant-admin, shipped):** Customers manage SAML/OIDC connections in **Users & Access**. Rows in `tenant_sso_connections` record `strategy` (`oidc`, `samlp`, `waad`, `google-apps`, `okta`), email `domains`, `auth0_connection_id`, optional Auth0 self-service `ticket_url`, and `status` (`pending_setup` \| `active` \| `disabled`). The API provisions and updates connections via `aiorg/auth0_mgmt.py` (`create_enterprise_sso_connection`, `update_enterprise_sso_connection`, `delete_enterprise_sso_connection`) bound to the tenant’s Auth0 Organization. When Management API credentials are unset locally, deterministic synthetic ids (`con_local_<uuid>`, …) keep dev/tests offline. `sync_self_signup_policy` toggles Auth0 DB `disable_signup` and Customer SPA `organization_usage` when backoffice flips `allow_self_signup`.

Tenant purge (`backoffice_mark_tenant_purged`) deletes `tenant_sso_connections`, `tenant_invitations`, and `tenant_users`, clears `auth0_org_id`, and the app layer should delete the Auth0 Organization where the Management API allows (section 9.5).

### 10.1 SOC 2 readiness map

This is a readiness map, not a SOC 2 report or attestation. Ception Labs already treats the three-role IAM split, OIDC, access logs, and `--verify` as SOC 2 CC6/CC7 controls for the static site. AIOrg inherits that bar and adds API, tenant, and LLM controls. Neither repo currently implements an account CloudTrail trail, Dependabot, or the tenant deletion/purge API. AWS WAF is skipped in this cut.

#### 10.1.1 What the plan already covers

These are plan controls. Current CDK and app code implement only part of them (section 3 and section 12).

| Trust principle | Control already in this plan or the app |
|---|---|
| Security (CC6) | No long-lived AWS keys. Humans use SSO; GitHub uses OIDC on `main` only. `aiorg-provisioning-supervisor` is human-only and can only widen provisioner/deployer policies. Permissions boundaries, `Project=aiorg` ABAC, deny role chaining, CloudTrail `SourceIdentity`. |
| Security (CC6) | Aurora in an isolated VPC, 0 NAT, not public. Lambdas reach it only through the HTTPS Data API. S3 Block Public Access, CloudFront OAC, TLS-only bucket policies. |
| Security / Confidentiality | TLS 1.2+ at CloudFront and API Gateway. HTTPS Data API. Aurora storage encryption. S3 SSE-S3. SQS SSE. Secrets Manager (AWS KMS at rest) for runtime secrets. No secret values in git, images, or GitHub. |
| Security | Prod fail-closed: reject `dev_bypass`, `local_vault`, unsigned webhooks, non-Bedrock LLM. Auth0 JWKS in prod. Postgres RLS via `app_user` and `app.current_tenant_id`. Embed uses `embed_key` + origin allowlist. Tavus webhook uses HMAC-SHA256. |
| Availability (A1) | Scale-to-zero serverless, DLQ, alarms, Aurora PITR 7 days, deletion protection, rolling `:live` deploy with alarm rollback. |
| Processing integrity | PR checks, immutable Lambda versions, expand/contract schema, versioned `/v1` API and planned `schema_version` envelopes, content-addressed blobs, append-only context versions. |
| Change management (CC8) | Push to `main` goes live only after required checks. GitHub OIDC on `main` assumes `aiorg-provisioner` and `aiorg-deployer`. SHA-pinned Actions. Supervisor cannot change infra. |
| Audit trail (CC6 / CC7) | Settled: human bootstrap verifies CloudTrail in `371544405947` and enables one multi-region management-event trail if missing. Trail bucket: versioning, Block Public Access, SSE, 365-day retention. Do not create a second trail. |
| Log retention (CC7) | Settled: 90 days for CloudWatch and access logs; 365 days for CloudTrail/security audit logs. |
| Public endpoint abuse (CC6 / A1) | Settled: API Gateway route throttling on public embed and webhook routes, plus Postgres-backed `/v1/embed` limits. No AWS WAF in this cut. Tavus HMAC; prod unsigned webhooks forbidden. |
| Confidentiality / disposal | Settled: first-class private API to flag a tenant for deletion (default purge in 30 days, restore allowed) and purge on schedule or immediately with override. Purge deletes S3 `<tenant_id>/`, subprocessor traces where possible, and Postgres tenant rows, then writes a PII-free 365-day audit event. |

#### 10.1.2 Remaining SOC 2 work

The settled SOC 2 and tenant-deletion choices above are architecture only. They are not implemented yet. Remaining SOC 2 work:

**1. Audit trail implementation (CC6 / CC7)**

- Application security audit log: `emit_security_audit` in `aiorg/security_audit.py` (section 13.1.1) is shipped for Auth0/onboarding paths; extend coverage for remaining secret CRUD and embed events as those routes gain instrumentation.
- Bootstrap must record whether the account trail already existed.

**2. Public endpoint implementation (CC6 / A1)**

Public routes today: `/healthz`, `/v1/health`, `/v1/embed/sessions`, `/v1/embed/sessions/{id}/complete`, `/v1/webhooks/tavus`, and static `/embed`.

- Replace the in-memory embed token bucket with the Postgres-backed limiter.
- Prod `ALLOW_UNSIGNED_WEBHOOKS` must be `0`. Empty `TAVUS_WEBHOOK_SECRET` must fail closed.
- Keep `tenants.max_concurrent_runs` and `monthly_token_budget` as spend caps after a request is accepted.

**3. CI supply chain and vulnerability scanning (CC7 / CC8)**

- PR checks include `pip-audit`, `npm audit`, and secret scanning (section 7.2).
- Dependabot for pip and npm, and `main` branch protection, are settled in section 13. Implementation has not started.

**4. Data and LLM privacy / retention (Confidentiality)**

- Prod LLM path is Bedrock Converse. AWS does not use Bedrock inputs/outputs to train foundation models. Confirm the account Bedrock data-retention setting at provision time.
- Approved subprocessors: Langfuse Cloud, Tavus, and Auth0. Tenant prompts and context leave AWS when those products are called. Document that in the vendor list.
- Gemini stays off in prod until Bedrock IDs exist; local `direct` Gemini is not a prod processor.
- Wire prod **EventBridge scheduled purge sweep** (schema + backoffice immediate purge shipped; account-wide scheduler enqueue still open).
- Individual user/contact deletion and export is a first-class API, designed later (section 9.6).
- Default retention: keep tenant data until an operator flags the tenant for deletion. Purge then runs at `purge_scheduled_at` (default +30 days) or immediately with override.
- GDPR/ISO 27701 day-0 notes (pinned Langfuse US host, trace retention, 7-day Aurora PITR expiry) are in section 13.

#### 10.1.3 Honest status

The plan is **not** “SOC 2 done.” IAM, encryption, tenant RLS, backups, change management, CloudTrail bootstrap, log retention, public-route throttling, tenant flag/purge, the Langfuse Cloud / Tavus / Auth0 subprocessor set, and the day-0 certification notes in section 13 are settled on paper. Individual DSAR API design is later. Implementation has not started.

---

## 11. External prerequisites

All architectural and policy decisions in this plan are settled. This branch does not implement. A live authenticated prod cut still needs these external inputs. Do not invent values.

1. **Auth0 tenant values:** domain, API audience, first Organization `org_id`.
2. **Dashlane `dl://` paths** for prod Tavus, Langfuse, Auth0, and remaining secrets.
3. **SNS alert email address** for `aiorg-prod-alerts`.

### 11.1 Implementation defaults (do not ask unless overriding)

| Item | Default |
|---|---|
| Langfuse host | Pin `LANGFUSE_HOST=https://us.cloud.langfuse.com` (US, AWS `us-west-2`). Do not leave the host empty. Traces when keys exist. |
| First production tenant slug | `dogfood` |
| Schema migrate | One-shot Data API migrate Lambda, expand-only, gated before `:live` shift and SPA publish |
| Lambda invoke target | Alias `:live`, never `$LATEST` |
| Default traffic shift | CodeDeploy `Linear10PercentEvery1Minute` with alarm rollback |
| Worker drain | Up to Lambda timeout ≤ 15 minutes; `N-1` and `N` overlap |
| SPA hashed-asset retention | Keep previous hashed bundles; do not delete at cutover |
| HTTP API version | `/v1/...` additive-only; breaking changes add `/v2/...` and keep `/v1` until clients move |
| Health check path | `/healthz` at root; `/v1/health` optional twin |
| Queue envelope | JSON with required `schema_version`; consumers accept current and previous version |
| CDK bootstrap | Check at first provision; bootstrap if needed |
| Gemini in prod | Claude-only until Bedrock IDs exist |
| Bucket / IAM names | As in sections 1.6 and 1.7 |
| Dispatch | EventBridge every minute → dispatcher Lambda → SQS |
| PR required checks | UI lint+build, website build, API pytest, `cdk synth`, supply-chain scans |
| Playwright on PR | Not required yet |
| CI deploy roles | Settled: GitHub OIDC on `main` assumes `aiorg-provisioner` for `cdk deploy` and `aiorg-deployer` for migrate, Lambda `:live` shift, SPAs, smoke. Supervisor stays human-only. |
| Release rule | Push to `main` goes live via `.github/workflows/deploy.yml` |
| Secret path | Dashlane → local SSO sync → Secrets Manager `aiorg/prod`; Lambdas read at runtime; GitHub has no Dashlane and no secret values |
| Alarm idle behavior | SQS/Lambda missing data = notBreaching |
| SPA bucket versioning | On, 30-day noncurrent expiry |
| Blob bucket versioning | Off |
| App / access log retention | 90 days CloudWatch and access logs |
| CloudTrail retention | 365 days |
| CloudTrail bootstrap | Human SSO: verify account `371544405947`; enable one multi-region trail if missing |
| PR supply-chain scans | `pip-audit`, `npm audit`, secret scanning |
| Prod unsigned webhooks | Forbidden (`ALLOW_UNSIGNED_WEBHOOKS=0`) |
| Public route throttle | API Gateway route throttling + Postgres-backed `/v1/embed` limits; no AWS WAF |
| Tenant deletion | Private API: flag (`purge_scheduled_at` default +30 days, restore allowed), then scheduled purge or immediate override |
| Tenant purge audit | PII-free event in the 365-day security audit log |
| Individual DSAR | First-class user/contact deletion and export API, designed later (section 9.6) |
| Alert routing | SNS `aiorg-prod-alerts` email only; Slack not on day one |
| Monthly budget | $50 `Project=aiorg`; alerts at 50/80/100% |
| Aurora PITR | 7 days |
| Subprocessors | Langfuse Cloud, Tavus, Auth0 |
| Security audit log | CloudWatch `aiorg-prod-security-audit`, 365 days: auth failures, RBAC changes, secret CRUD, tenant-admin actions |
| GitHub `main` | Branch protection: required checks, no force-push, PR required. Dependabot for pip and npm |
| Aurora PITR drill | Quarterly throwaway restore; record result; delete the drill cluster |
| ISMS records | Scope, asset inventory, risk register, vendor DPA list. Docs only |
| Langfuse US region | `https://us.cloud.langfuse.com` |
| Langfuse trace retention | Record the Cloud plan window in the vendor DPA record. Hobby is 30-day data access. |
| Aurora PITR expiry | Deleted rows remain restorable for 7 days, then expire |

---

## 12. Doc mismatches (do not edit here)

- `docs/architecture/infrastructure.md` local LLM `local_deterministic` vs `devops/local/.env` `direct`.
- Same file says `deploy.sh` builds the UI; the script does not.
- `devops/AGENTS.md` says `dcli exec` and command `deploy`; script uses `dcli read`; working command is `devops/prod/deploy.sh`.
- CDK comments say application code is absent; it is present; Lambda wiring is not.
- App DB path is TCP; this topology requires Data API.
- Current UI CloudFront maps 403/404 to `index.html`; this topology uses extensionless SPA rewrite and real asset 404s.
- HTTP routes are already `/v1/...`, but `/embed` is unversioned, there is no CI guard for additive-only `/v1` or required `/v2` on breaks, and there is no SQS envelope/`schema_version` yet.
- `docs/architecture/` has no ISMS scope, asset inventory, risk register, vendor DPA records, application security audit log, Dependabot, PITR restore-drill procedure, individual DSAR API, or ISO 42001 / GDPR notes. Section 13 is the plan for those day-0 certification notes. Architecture docs are not edited on this branch.
- Prod `.env` leaves `LANGFUSE_HOST` empty. This plan pins it to `https://us.cloud.langfuse.com`.

---

## 13. Day-0 certification notes

This section holds the $0 day-0 notes for ISO/IEC 27001, ISO/IEC 42001, and GDPR / CCPA / ISO 27701. None of these is a certificate. ISO certificates still need an operating management system and an accredited audit. HIPAA is out of scope. No WAF, paid SIEM, or paid scanner.

These notes reuse the existing AWS, GitHub, Langfuse Cloud, Postgres, and docs stack. Implementation has not started.

### 13.1 ISO/IEC 27001

Application security audit log, GitHub `main` protection, Dependabot, PITR restore drills, and ISMS records. Subsections 13.1.1–13.1.4.

#### 13.1.1 Application security audit log

CloudWatch log group `aiorg-prod-security-audit`, retention 365 days. **Shipped (`26_12_27_auth0`):** `services/api/code/aiorg/security_audit.py` emits one JSON object per event via `logging.getLogger("aiorg.security_audit")` (`SECURITY_AUDIT_LOGGER_NAME`). Call sites use `emit_security_audit(event_type, tenant_id=..., actor_id=..., ip_address=..., outcome="success"|"denied"|"failure", detail={...})`.

Each record includes:

| Field | Content |
|---|---|
| `log_group` | Always `aiorg-prod-security-audit` (`LOG_GROUP`) |
| `timestamp` | UTC ISO-8601 |
| `event_type` | Stable slug (e.g. `auth.jwt_invalid`, `auth.tenant_unresolved`, invitation and SSO mutations, backoffice actions) |
| `tenant_id`, `actor_id`, `ip_address` | When known |
| `outcome` | `success`, `denied`, or `failure` — `denied`/`failure` log at **warning**, else **info** |
| `detail` | Arbitrary JSON object passed through `_redact()` |

**Redaction:** Keys whose lowercase name contains `secret`, `token`, `password`, `private_key`, `authorization`, `api_key`, `credential`, or `client_secret` become `[REDACTED]`, except an allowlist of non-secret metering keys (`token_scope`, `token_balance`, `default_starter_tokens`, `initial_tokens`, `amount_tokens`, `delta_tokens`, `tokens_burned`, `auth_channel`). Nested dicts/lists are walked; `UUID` values stringify. The serialized payload is written as a single JSON line (no raw JWTs, connector credentials, or Management API secrets).

Write events for (non-exhaustive):

- Auth failure: invalid/expired JWT, wrong `aud`/`iss`, missing or unknown `org_id`, suspended user, prod `dev_bypass` attempt, disjoint customer/backoffice audience, embed origin or key failure.
- Directory & SSO: invitation create/accept/revoke, user removal, Enterprise SSO connection create/update/delete.
- RBAC change: group create/rename, membership change, swimlane or node permission change, tenant-admin flag change.
- Secret CRUD: create, rotate, delete (secret id and name only in `detail`).
- Tenant-admin / backoffice: user invite, signup-settings PATCH, tenant create, flag/restore, and section 9.5 purge completion.

Ordinary request logs stay on the 90-day Lambda/API log groups in section 8.1.

#### 13.1.2 GitHub `main` protection and Dependabot

- Protect `main`: require the section 7.2 checks, require a pull request, block force-push, block deletion.
- Add `.github/dependabot.yml` for pip and npm on the paths in section 7.2.
- Keep SHA-pinned Actions and the `pip-audit` / `npm audit` / secret-scan jobs.
- GitHub branch protection and Dependabot are $0 on this repo.

#### 13.1.3 Aurora PITR restore drills

Cadence: quarterly, and after any change to the restore path.

1. Restore the production cluster with PITR to a throwaway cluster in `371544405947`. Tag it `Project=aiorg` and `Purpose=pitr-drill`.
2. Enable Data API on the throwaway cluster. Read one known non-secret row. Do not redirect production Lambdas.
3. Record drill date, operator, restore timestamp, verification result, and deletion of the throwaway cluster in the ISMS records.
4. Delete the throwaway cluster the same day.

RPO/RTO targets stay as in section 9.1. A failed drill is an incident under section 9.4.

#### 13.1.4 ISMS scope, assets, risk register, vendor DPAs

Write these as docs. No new SaaS.

**ISMS scope.** AIOrg production in shared account `371544405947`, region `us-east-1`: the three hosts in section 1, `AIOrgProdStack`, GitHub repo `brooks-adcock/AIOrg`, Auth0, Langfuse Cloud, Tavus, and Dashlane. Ception Labs website resources in the same account are in scope only as coexistence boundaries (section 2). Shared items: account, region, hosted zone, GitHub OIDC provider, one multi-region CloudTrail.

**Asset inventory.** `Project=aiorg` AWS resources, GitHub repo and OIDC roles, Auth0 tenant/Organizations, Langfuse Cloud project, Tavus, Dashlane, Secrets Manager `aiorg/prod/*`, Aurora, blob bucket, SPA buckets, log buckets.

**Risk register.** At least: shared-account blast radius, public embed/webhook abuse, tenant data leaving AWS to Langfuse/Tavus/Auth0, secret leakage, failed restore, supply-chain compromise, rolling-deploy contract break. Each risk has an owner, treatment, and the control that covers it.

**Vendor DPA records.** Keep the current DPA or terms URL, data region, and subprocessors-of-subprocessor note for AWS, Auth0, Langfuse Cloud, Tavus, GitHub, and Dashlane. Record the date checked. Do not invent a signed DPA that has not been retrieved.

Access reviews stay quarterly, or after each IAM widen, as in section 9.3: SSO, GitHub, and Auth0 admin membership.

### 13.2 ISO/IEC 42001

Once `llm.py` is wired to the Langfuse SDK:

- Platform System Prompts use Langfuse immutable prompt versions, `production` labels, and per-version JSON config for model id and parameters.
- Each generation links its trace to the prompt version and model that produced it. Store `agent_runs.langfuse_trace_id`.
- Use Langfuse Datasets and Evaluations for prompt/model checks.

Tenant prompts and models stay in Postgres `agent_versions` (`prompt`, `model`, `created_by`, `created_at`). That table is the tenant-side version record. Langfuse does not replace it.

Current code does not emit Langfuse traces or fetch Langfuse prompts. System prompts still live in `EXECUTION_HARNESS` and `_COEDITOR_SYSTEM`. Protected `production` labels and Langfuse prompt audit logs are paid Langfuse features and are not required for this $0 day-0 note.

### 13.3 GDPR / CCPA / ISO 27701

- Individual user and CRM contact deletion and export is a first-class API, designed later (section 9.6), alongside tenant purge (section 9.5).
- Individual deletion may require LLM scans of unstructured context, such as call transcripts and context documents, and replacement of the target user's name and identifiers with `REDACTED`. Keep the shared transcript or context artifact; do not delete it for one person's request.
- Pin `LANGFUSE_HOST=https://us.cloud.langfuse.com`. That is the Langfuse Cloud US region (AWS `us-west-2`). `https://cloud.langfuse.com` is the EU host; do not use it for this prod cut.
- Record Langfuse trace retention from the Cloud plan in the vendor DPA record. Hobby data access is 30 days. Tenant purge still deletes Langfuse traces where the vendor API allows it (section 9.5).
- Deleted tenant, user, and contact rows remain in Aurora PITR until the 7-day backup window expires. After that window they are unrestorable from PITR. Document this in the privacy records.
