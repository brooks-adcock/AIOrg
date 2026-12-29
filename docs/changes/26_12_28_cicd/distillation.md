# Context Distillation

**Branch:** `26_12_28_cicd`
**Created:** `2026-12-28`

---

## Architecture Relevant to This Change

### 1. CDK Stack (`devops/prod/cdk/stacks/aiorg_stack.py`)
- Defines `AIOrgStack` (`AIOrgProdStack` in account `371544405947`, `us-east-1`):
  - 5 S3 buckets (`aiorg-website-prod-371544405947`, `aiorg-ui-prod-371544405947`, `aiorg-backoffice-prod-371544405947`, `aiorg-blobs-prod-371544405947`, `aiorg-logs-prod-371544405947`) with `BlockPublicAccess.BLOCK_ALL`.
  - 3 CloudFront distributions (`aiorg.ceptionlabs.ai`, `app.aiorg.ceptionlabs.ai`, `backoffice.aiorg.ceptionlabs.ai`) with OAC and `SpaRewriteFunction`.
  - Isolated VPC (`max_azs=2`, `nat_gateways=0`) + Aurora PostgreSQL 17 Serverless v2 (`enable_data_api=True`, `min_capacity=0`, `backup_retention=7 days`, `deletion_protection=True`).
  - 5 Python 3.12 Lambdas outside the VPC:
    - `WebsiteFormLambda` (`aiorg-website-form-lambda`, asset `devops/prod/lambda`)
    - `ApiLambda` (`aiorg-api-lambda`, bundled asset)
    - `WorkerLambda` (`aiorg-worker-lambda`, bundled asset)
    - `DispatcherLambda` (`aiorg-dispatcher-lambda`, bundled asset)
    - `MigrateLambda` (`aiorg-migrate-lambda`, bundled asset)
  - 5 `:live` aliases (`WebsiteFormLambdaAliaslive4DB2A4D1`, `ApiLambdaAliasliveB7267959`, `WorkerLambdaAliaslive897388FF`, `DispatcherLambdaAliaslive17EB043B`, `MigrateLambdaAliaslive28B65D93`) wired to Function URL, API Gateway HTTP API, SQS event source, EventBridge rule, and CodeDeploy application `aiorg-prod-lambdas` (`aiorg-api-lambda-live`, `aiorg-worker-lambda-live`).

### 2. Production Deploy & Verify Scripts (`devops/prod/deploy.sh`, `devops/prod/verify.sh`, `devops/prod/bootstrap_iam.sh`)
- `devops/prod/deploy.sh` orchestrates 6 steps (`checks`, `infra`, `schema`, `backend`, `frontends`, `verify`).
- In GitHub Actions (`.github/workflows/deploy.yml`):
  - Step `infra` runs under `aiorg-provisioner`: `./devops/prod/deploy.sh --skip-checks --steps infra`.
  - Steps `schema,backend,frontends,verify` run under `aiorg-deployer`: `./devops/prod/deploy.sh --skip-checks --steps schema,backend,frontends,verify`.
- `devops/prod/verify.sh` runs HTTP checks (`/healthz`, `/v1/health`, 3 SPA roots + security headers + `/assets/does-not-exist-404-check.js` 404, `POST /api/form_request`) and AWS posture checks (VPC NAT gateway count = 0, Aurora Data API + encryption + deletion protection + backup retention, S3 public access blocks, Lambdas not in VPC, `aiorg-prod-security-audit` retention = 365).
- `devops/prod/bootstrap_iam.sh` applies `permissions-boundary.json`, `trust-policies.json`, `provisioner-policy.json`, `deployer-policy.json`, and `supervisor-policy.json`.

### 3. GitHub Workflows (`.github/workflows/pr-checks.yml`, `.github/workflows/deploy.yml`, `.github/dependabot.yml`)
- `pr-checks.yml` runs on `pull_request` to `main` with path filtering (`changes`), executing `workflow-lint`, `ui`, `website`, `backoffice`, `api-tests`, `cdk-synth`, and `supply-chain`.
- `deploy.yml` runs on `push` to `main` (ignoring `docs/**` and `**/*.md`) and `workflow_dispatch`, running `gates` followed by `deploy`.
- `services/api/code/tests/test_cdk_stack_and_ci.py` enforces CDK synthesis invariants and workflow SHA-pinning / secret-hygiene rules.
