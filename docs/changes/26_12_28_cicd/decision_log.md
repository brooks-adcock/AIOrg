# Decision Log

**Branch:** `26_12_28_cicd`
**Created:** `2026-12-28`

## Context

Production CI/CD deployments (`.github/workflows/deploy.yml`, `.github/workflows/pr-checks.yml`, `devops/prod/deploy.sh`, `devops/prod/cdk/stacks/aiorg_stack.py`, and `devops/prod/iam/`) have been failing and taking a long time due to several non-standard configurations:

1. `aiorg_stack.py` binds all 5 `:live` aliases (`fn.add_alias("live")`) to `fn.current_version` while setting `update_policy = None`. Every `cdk deploy` (`--steps infra`) immediately flips all `:live` aliases to the new version **before** `schema` migrations run and deletes version `N-1`, causing Step 4 (`run_backend_shift`) to see `prev == new_version` and skip CodeDeploy with no `N-1` rollback version left in AWS.
2. `_bundled_api_lambda_code()` passes the entire `_REPO_ROOT` to `lambda_.Code.from_asset(str(_REPO_ROOT), ...)` with no scoped `asset_hash` and no local wheel bundler, causing every commit (even README or frontend edits) to invalidate the Lambda asset hash, pull the 1.5 GB `public.ecr.aws/sam/build-python3.12:latest` container, and rebuild all wheels 2–3 times per pipeline.
3. `devops/prod/deploy.sh` runs `run_backend_shift` before `run_schema` in `main()`, omits the required `CurrentVersion` key in `codedeploy_appspec()`, shifts `aiorg-api-lambda` and `aiorg-worker-lambda` serially, and re-runs `npm ci && npm run build` sequentially without caching.
4. `devops/prod/iam/provisioner-policy.json` and `devops/prod/iam/deployer-policy.json` in git are out of sync with the live inline policies in AWS (which were patched during incident triage earlier today), both `provisioner-policy.json` and `permissions-boundary.json` contain invalid S3 condition keys (`s3:PublicAccessBlockConfiguration` / `s3:x-amz-public-access-block-configuration`), and `bootstrap_iam.sh` lacks 5-version pruning for `aiorg-permissions-boundary`.
5. `.github/workflows/pr-checks.yml` and `.github/workflows/deploy.yml` pin deprecated Node 20 action SHAs (`checkout@v4`, `setup-node@v4`, `setup-python@v5`, `configure-aws-credentials@v4`), omit `npm`/`pip` caching in `deploy.yml`, and `.github/dependabot.yml` lacks `groups:`.

## Grooming Decisions (2026-12-28)

1. **Retained `BootstrapVersion` + Stable `*Aliaslive*` Logical IDs in CDK (`aiorg_stack.py`):**
   - **Context:** Calling `fn.add_alias("live")` binds `AWS::Lambda::Alias` to `fn.current_version`, whose logical ID changes on every code/config edit (`<Fn>CurrentVersion<hash>`), forcing CloudFormation to update `:live` during `cdk deploy` (`--steps infra`) and delete `N-1`. Removing `AWS::Lambda::Alias` from CDK altogether would delete the existing `*Aliaslive*` resources referenced by API Gateway, SQS, EventBridge, Function URL, and CodeDeploy.
   - **Decision:** Replace `fn.add_alias("live")` with `_add_bootstrap_live_alias(fn)` creating `lambda_.Version(fn, "BootstrapVersion", lambda_=fn, removal_policy=RemovalPolicy.RETAIN)` and `lambda_.Alias(fn, "Aliaslive", alias_name="live", version=bootstrap_version)` (with `update_policy = None`). Because `BootstrapVersion` has a static logical ID and unchanged `Properties: {"FunctionName": {"Ref": "<Fn>"}}`, CloudFormation updates `$LATEST` on `cdk deploy` without touching `BootstrapVersion` or `Aliaslive` on subsequent deploys, leaving `:live` on `N-1` until `deploy.sh` shifts it and retaining old versions.
   - **Consequences:** Preserves all 5 `*Aliaslive*` logical IDs in CloudFormation, stops `cdk deploy` from mutating `:live` before migrations, and retains `N-1` versions for rollback.
2. **Scoped Custom Asset Hash + Host `ILocalBundling` with Docker Fallback (`aiorg_stack.py`):**
   - **Context:** Passing `_REPO_ROOT` without a custom asset hash invalidates the Lambda asset on every commit in the repo, and pulling `public.ecr.aws/sam/build-python3.12:latest` on every `cdk synth` and `cdk deploy` adds ~75–110s of container pull and uncached `pip install` overhead.
   - **Decision:** Compute a deterministic SHA-256 `asset_hash` (`AssetHashType.CUSTOM`) over only `services/api/requirements.txt`, `services/api/code/` (excluding `tests/`, `__pycache__/`, `.pytest_cache/`), and `services/db/migrations/`, and provide an `ILocalBundling` implementation (`--platform manylinux2014_x86_64 --implementation cp --python-version 3.12 --only-binary=:all:`) backed by the Docker `BundlingOptions` fallback (with `PIP_CACHE_DIR=/tmp/pip-cache` and excluding `tests/`). Also pass `-c aws:cdk:bundling-stacks=[]` on template-only `cdk synth --no-lookups` checks and remove the redundant `python devops/prod/cdk/app.py` invocation before `cdk synth`.
   - **Consequences:** Non-backend commits do not rebuild or redeploy Lambda assets; `cdk synth` in CI drops from ~75s to ~5s; production Lambda bundles no longer include `services/api/code/tests/`.
3. **Strict `schema`-Before-`backend` Rollout Ordering, Valid CodeDeploy AppSpec & Parallel Shifts (`deploy.sh`):**
   - **Context:** `deploy.sh:516-517` ran `run_backend_shift` before `run_schema` so `aiorg-migrate-lambda:live` would have new code, which also shifted `api` and `worker` `:live` before migrations ran. In addition, `codedeploy_appspec()` omitted `CurrentVersion`, and `shift_alias_codedeploy()` ran `api` and `worker` shifts serially.
   - **Decision:** Move `publish_lambda_version "aiorg-migrate-lambda"` + `update_alias_atomic "aiorg-migrate-lambda"` into `run_schema()`, execute `run_schema` before `run_backend_shift` in `main()`, add `"CurrentVersion": str(current_version)` to `codedeploy_appspec()`, and run `aiorg-api-lambda` and `aiorg-worker-lambda` CodeDeploy shifts in parallel when `prev != new_version`.
   - **Consequences:** Migrations from the current commit run on `aiorg-migrate-lambda:live` while `api`, `worker`, `dispatcher`, and `website-form` `:live` remain on `N-1`; CodeDeploy AppSpecs pass validation; parallel shifts cut rollout time in half.
4. **Sync Committed IAM Policies with Live AWS & Add 5-Version Pruning to `bootstrap_iam.sh`:**
   - **Context:** Live `aiorg-provisioner-inline` and `aiorg-deployer-inline` in AWS already include the permissions added during today's deploy recovery (`AssumeCdkBootstrapRoles`, `AllowDeployAndVerifySupportReads`, `s3:GetBucketPublicAccessBlock`, `lambda:CreateAlias`, `lambda:GetFunctionConfiguration`, `codedeploy:ListDeploymentGroups`, `aiorg-website-form-lambda*`, and specific `rds:Create*`/`ec2:Create*` denies instead of `rds:*`/`ec2:*`), whereas the committed `provisioner-policy.json` and `deployer-policy.json` files were left stale.
   - **Decision:** Sync `devops/prod/iam/provisioner-policy.json` and `devops/prod/iam/deployer-policy.json` with live AWS, fix the S3 public-access-block condition keys in `provisioner-policy.json` and `permissions-boundary.json`, and add managed-policy version pruning to `devops/prod/bootstrap_iam.sh`. Because live AWS already has the working runtime permissions on `aiorg-provisioner`, `aiorg-deployer`, and `aiorg-permissions-boundary` (`v7`), this change deploys through a normal PR and `main` merge without requiring an out-of-band IAM bootstrap before merge.

## Open Questions

| Question | Raised in | Status |
|----------|-----------|--------|

## References

- `docs/devops_plan.md` (§4 IAM, §7 CI/CD and release flow)
- `docs/architecture/infrastructure.md`
- `/Users/brooksadcock/Projects/CeptionLabs/.github/workflows/deploy-website.yml`
- `/Users/brooksadcock/Projects/CeptionLabs/website/devops/prod/bootstrap_iam.py`
