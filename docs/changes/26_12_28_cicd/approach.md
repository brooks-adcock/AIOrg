# Approach — CI/CD & Production Deployment Remediation (`26_12_28_cicd`)

## Overview

We will remediate the five root causes of CI/CD deployment failures and slow runtimes across two phases:

1. **Phase 1 — CDK Bundling, `:live` Alias/Version Stability & IAM Policy Synchronization (`devops/prod/cdk/stacks/aiorg_stack.py`, `devops/prod/iam/*`, `devops/prod/bootstrap_iam.sh`):**
   - Decouple CloudFormation `cdk deploy` (`--steps infra`) from `:live` alias shifts and `N-1` version deletion by binding each `:live` alias in CDK to a retained `BootstrapVersion` (`lambda_.Version(fn, "BootstrapVersion", lambda_=fn, removal_policy=RemovalPolicy.RETAIN)`) while preserving the exact existing `*Aliaslive*` CloudFormation logical IDs.
   - Scope `_bundled_api_lambda_code()`'s asset hash (`AssetHashType.CUSTOM`) to `services/api/requirements.txt`, `services/api/code/` (excluding `tests/`, `__pycache__/`, `.pytest_cache/`), and `services/db/migrations/`, and add host/CI `ILocalBundling` (`pip install --platform manylinux2014_x86_64 --implementation cp --python-version 3.12 --only-binary=:all:`) with Docker fallback so non-backend commits never rebuild or redeploy Lambdas and backend builds use cached wheels without pulling a 1.5 GB SAM image.
   - Synchronize `devops/prod/iam/provisioner-policy.json` and `devops/prod/iam/deployer-policy.json` with the live AWS policies, fix the invalid S3 public-access-block condition keys in `provisioner-policy.json` and `permissions-boundary.json`, and add 5-version pruning to `devops/prod/bootstrap_iam.sh`.
2. **Phase 2 — `deploy.sh` Rollout Ordering, CodeDeploy AppSpec & Parallel Shift, GitHub Actions Caching/Node 24 SHAs & Dependabot Grouping (`devops/prod/deploy.sh`, `.github/workflows/*`, `.github/dependabot.yml`, `docs/devops_plan.md`):**
   - Fix `devops/prod/deploy.sh` so `run_schema` runs **before** `run_backend_shift`, publishing and updating `aiorg-migrate-lambda:live` inside `run_schema` before invoking migrations while `api`, `worker`, `dispatcher`, and `website-form` `:live` remain on `N-1`.
   - Fix `codedeploy_appspec()` to include the required `"CurrentVersion"` property alongside `"TargetVersion"`, shift `aiorg-api-lambda` and `aiorg-worker-lambda` in parallel when `prev != new_version`, skip redundant SPA rebuilds when `SKIP_SPA_BUILD=1` and `dist/index.html` already exists, and query `aws cloudfront list-distributions` once per deploy instead of three times.
   - Upgrade all GitHub Actions in `pr-checks.yml` and `deploy.yml` from deprecated Node 20 SHAs to Node 24 40-char commit SHAs, add `cache: npm` and `cache: pip` to `deploy.yml`, remove duplicate `python devops/prod/cdk/app.py` invocations before `cdk synth`, pass `-c aws:cdk:bundling-stacks=[]` for template-only `cdk synth --no-lookups`, and add `groups:` to `.github/dependabot.yml`.

## Delegation & Verification Rule (Hard Invariant)

Implementation work and test authoring are strictly separated across subagent delegations:
1. **Implementation Delegees (`Impl Delegee`)** modify only infrastructure, deployment scripts, workflows, IAM policies, and documentation. They **never** write or edit test files (`tests/*`).
2. **Test Delegees (`Test Delegee`)** are separate subagents that author unit and contract tests in `services/api/code/tests/test_cdk_stack_and_ci.py` directly from the specification and contract.

---

## Where the Code Goes

### 1. CDK Bundling & `:live` Alias/Version Stability (`devops/prod/cdk/stacks/aiorg_stack.py`)

- **Scoped Custom Asset Hash (`_compute_api_lambda_asset_hash()`) & Local/Docker Bundling (`_bundled_api_lambda_code()`):**
  - Compute a deterministic SHA-256 digest over:
    - `services/api/requirements.txt`
    - All files under `services/api/code/` excluding `tests/`, `__pycache__/`, `.pytest_cache/`, and `*.pyc`
    - All files under `services/db/migrations/`
  - Implement an `@jsii.implements(ILocalBundling)` bundler class `_LocalApiLambdaBundling`:
    - Runs `sys.executable -m pip install --platform manylinux2014_x86_64 --implementation cp --python-version 3.12 --only-binary=:all: -r <filtered_reqs> -t <output_dir> --quiet` (filtering `^pytest`), copies `services/api/code/` (excluding `tests`, `__pycache__`, `.pytest_cache`, `*.pyc`) into `<output_dir>`, copies `services/db/migrations/` into `<output_dir>/migrations`, and returns `True` on success (`False` on any error so CDK falls back to Docker).
  - Keep `BundlingOptions` Docker fallback with `environment={"PIP_CACHE_DIR": "/tmp/pip-cache"}` and excluding `services/api/code/tests` when copying to `/asset-output/`.
  - Pass `asset_hash=_compute_api_lambda_asset_hash()` and `asset_hash_type=AssetHashType.CUSTOM` to `lambda_.Code.from_asset(str(_REPO_ROOT), ...)`.
- **Retained `BootstrapVersion` & Stable `*Aliaslive*` Logical IDs (`_add_bootstrap_live_alias(fn)`):**
  - Define:
    ```python
    def _add_bootstrap_live_alias(fn: lambda_.Function) -> lambda_.Alias:
        bootstrap_version = lambda_.Version(
            fn,
            "BootstrapVersion",
            lambda_=fn,
            removal_policy=RemovalPolicy.RETAIN,
        )
        alias = lambda_.Alias(
            fn,
            "Aliaslive",
            alias_name="live",
            version=bootstrap_version,
        )
        alias.node.default_child.cfn_options.update_policy = None
        return alias
    ```
  - Use `_add_bootstrap_live_alias` for `website_form_lambda`, `api_lambda`, `worker_lambda`, `dispatcher_lambda`, and `migrate_lambda`, and keep `live_alias.node.default_child.cfn_options.update_policy = None` after `LambdaDeploymentGroup` creation on `api_live` and `worker_live`.
  - Construct paths remain `AIOrgProdStack/<FnId>/Aliaslive/Resource`, preserving all 5 CloudFormation logical IDs (`WebsiteFormLambdaAliaslive4DB2A4D1`, `ApiLambdaAliasliveB7267959`, `WorkerLambdaAliaslive897388FF`, `DispatcherLambdaAliaslive17EB043B`, `MigrateLambdaAliaslive28B65D93`).

### 2. IAM Policy Sync & `bootstrap_iam.sh` Version Pruning (`devops/prod/iam/*`, `devops/prod/bootstrap_iam.sh`)

- **`devops/prod/iam/provisioner-policy.json` (modify):**
  - Sync with live `aiorg-provisioner-inline` in AWS:
    - Add `AssumeCdkBootstrapRoles` (`sts:AssumeRole`, `sts:TagSession` on `arn:aws:iam::371544405947:role/cdk-hnb659fds-*-371544405947-us-east-1`).
    - Include `ssm:GetParameters` in `CdkBootstrapAndAssets` and `arn:aws:iam::371544405947:role/aiorg-scheduler` in `PassRuntimeLambdaRolesOnly`.
    - Replace the invalid `s3:PublicAccessBlockConfiguration` condition key in `DenyPublicAccessWeakening` with an unconditional deny on `s3:DeleteBucketPublicAccessBlock`.
- **`devops/prod/iam/deployer-policy.json` (modify):**
  - Sync with live `aiorg-deployer-inline` in AWS:
    - `InvokeMigrateAndSmoke`: allow both unaliased and `:*` ARNs for `aiorg-migrate-lambda` and `aiorg-api-lambda`.
    - `PublishLambdaVersionsAndShiftLiveAliases`: include `lambda:CreateAlias`, `lambda:GetFunctionConfiguration`, `codedeploy:ListApplications`, `codedeploy:ListDeploymentGroups`, and `arn:aws:lambda:us-east-1:371544405947:function:aiorg-website-form-lambda*`.
    - `PublishSpaObjectsAndVerifyBuckets`: include `s3:GetBucketPublicAccessBlock`, `arn:aws:s3:::aiorg-blobs-prod-371544405947`, and `arn:aws:s3:::aiorg-logs-prod-371544405947`.
    - `AllowDeployAndVerifySupportReads`: allow `cloudfront:ListDistributions`, `ec2:DescribeVpcs`, `ec2:DescribeNatGateways`, `rds:DescribeDBClusters`, `logs:DescribeLogGroups`, `cloudformation:DescribeStacks`, `cloudformation:ListStackResources`, and `cloudformation:GetTemplate` on `*`.
    - `DenyInfraProvisioning`: replace wildcard `rds:*` and `ec2:*` with mutating actions (`rds:Create*`, `rds:Delete*`, `rds:Modify*`, `rds:Reboot*`, `rds:Restore*`, `rds:Start*`, `rds:Stop*`, `ec2:Create*`, `ec2:Delete*`, `ec2:Modify*`, `ec2:RunInstances`, `ec2:TerminateInstances`).
- **`devops/prod/iam/permissions-boundary.json` (modify):**
  - Add `sts:TagSession` alongside `sts:AssumeRole` in `AllowAiorgNamedAndCdkBootstrapResources`.
  - Replace the invalid `s3:x-amz-public-access-block-configuration` condition key in `DenyWeakenPublicAccess` with an unconditional deny on `s3:DeleteBucketPublicAccessBlock`.
- **`devops/prod/bootstrap_iam.sh` (modify) & `devops/prod/iam/README.md` (modify):**
  - In `ensure_boundary_policy()`, list existing non-default policy versions via `aws iam list-policy-versions` and delete the oldest non-default version(s) when total version count is `>= 5` before calling `aws iam create-policy-version --set-as-default`.

### 3. Production Deploy Script (`devops/prod/deploy.sh`)

- **Step 1 (`run_checks`):** Remove the duplicate `"$cdk_py" app.py` call before `npx --yes aws-cdk@2 synth --no-lookups` and pass `-c aws:cdk:bundling-stacks=[]` to `cdk synth --no-lookups`.
- **Step 3 (`run_schema`) Before Step 4 (`run_backend_shift`):**
  - In `main()`, execute `if step_enabled schema; then run_schema; fi` **before** `if step_enabled backend; then run_backend_shift; fi`.
  - In `run_schema()`, publish the new version of `aiorg-migrate-lambda` (`migrate_ver="$(publish_lambda_version "aiorg-migrate-lambda")"`) and atomically update `aiorg-migrate-lambda:live` (`update_alias_atomic "aiorg-migrate-lambda" "$migrate_ver"`) before invoking `aiorg-migrate-lambda:live`.
  - In `run_backend_shift()`, remove `aiorg-migrate-lambda` (already updated in `run_schema` when `schema` ran; or update it in `run_backend_shift` only if `! step_enabled schema`).
- **CodeDeploy AppSpec & Parallel Alias Shifting (`codedeploy_appspec`, `shift_alias_codedeploy`, `run_backend_shift`):**
  - Update `codedeploy_appspec()` to take `(fn_name, alias_name, current_version, target_version)` and include `"CurrentVersion": str(current_version)` and `"TargetVersion": str(target_version)` in `Properties`.
  - In `run_backend_shift()`, publish versions for `aiorg-api-lambda` and `aiorg-worker-lambda`, then launch `shift_alias "aiorg-api-lambda" "$api_ver"` and `shift_alias "aiorg-worker-lambda" "$worker_ver"` in parallel background jobs (`&`) and wait on both PIDs (failing closed if either exits non-zero), followed by atomic alias updates for `aiorg-dispatcher-lambda` and `aiorg-website-form-lambda`.
- **Frontend Publishing (`publish_spa`, `run_frontends`):**
  - Fetch `aws cloudfront list-distributions --output json` once in `run_frontends()` and resolve each alias locally with `jq`.
  - Support `SKIP_SPA_BUILD=1`: when `SKIP_SPA_BUILD=1` and `$service_dir/dist/index.html` already exists, skip `npm ci && npm run build` inside `publish_spa` and upload the prebuilt `dist/` directly.

### 4. GitHub Actions Workflows & Dependabot (`.github/workflows/pr-checks.yml`, `.github/workflows/deploy.yml`, `.github/dependabot.yml`, `docs/devops_plan.md`)

- **Upgrade to Node 24 40-char Action SHAs in `pr-checks.yml` & `deploy.yml`:**
  - `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` (`# v7.0.1`)
  - `actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` (`# v7.2.0`)
  - `actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` (`# v7.1.0`)
  - `aws-actions/configure-aws-credentials@789683517d297d8e6dae7a179e3ab5483a61a739` (`# v6.3.3`)
- **Eliminate Duplicate `cdk synth` Bundling & Add Caching in `pr-checks.yml` & `deploy.yml`:**
  - In `pr-checks.yml` (`cdk-synth`) and `deploy.yml` (`gates`): remove `devops/prod/cdk/.venv/bin/python devops/prod/cdk/app.py` and run `AIORG_CDK_SKIP_BUNDLING_DEPS=1 npx --yes aws-cdk@2 synth --no-lookups >/dev/null`.
  - In `deploy.yml`: configure `cache: npm` (with `cache-dependency-path` across `services/ui/code/package-lock.json`, `services/website/code/package-lock.json`, `services/backoffice/code/package-lock.json`) and `cache: pip` (with `cache-dependency-path` across `services/api/requirements.txt` and `devops/prod/cdk/requirements.txt`) on both `gates` and `deploy` jobs, and build the 3 SPAs in parallel in `gates`.
- **Group Dependabot PRs (`.github/dependabot.yml`):**
  - Add a `groups:` block (`dependencies: { patterns: ["*"] }`) under each of the 5 ecosystems (`services/api`, `devops/prod/cdk`, `services/ui/code`, `services/website/code`, `services/backoffice/code`).
- **Update Durable Docs (`docs/devops_plan.md`):**
  - Document the retained `BootstrapVersion` `:live` alias pattern, scoped CDK bundling, and `run_schema`-before-`run_backend_shift` execution in `docs/devops_plan.md`.
