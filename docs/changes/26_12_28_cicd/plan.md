# Plan — `26_12_28_cicd`

**Goal:** Remediate CI/CD deployment failures and slow runtimes by decoupling CDK `infra` deploys from `:live` alias shifts and `N-1` version deletion, scoping and caching Lambda asset bundling, fixing `deploy.sh` step ordering (`schema` before `backend`), CodeDeploy AppSpec generation (`CurrentVersion`), and parallel alias shifting, syncing committed IAM policies and `bootstrap_iam.sh` version pruning with live AWS, upgrading GitHub Actions to Node 24 SHAs with `npm`/`pip` caching, and grouping Dependabot PRs.

**Delegation Rule (Hard Invariant):** Implementation steps (`Impl Delegee`) and test steps (`Test Delegee`) are strictly separated. An implementation delegee **never** writes or edits test files; a separate test delegee writes tests directly from the spec and contract to objectively verify each phase.

---

## Phase 1 — CDK Bundling, `:live` Alias/Version Stability & IAM Policy Synchronization

### Step 1A (Impl Delegee) — Scoped Lambda Asset Hash, Host `ILocalBundling` & Retained `BootstrapVersion` `:live` Aliases
**What:**
Update `devops/prod/cdk/stacks/aiorg_stack.py`:
1. Add `_compute_api_lambda_asset_hash() -> str` computing a deterministic SHA-256 digest over `services/api/requirements.txt`, `services/api/code/**` (excluding `tests/`, `__pycache__/`, `.pytest_cache/`, `*.pyc`), and `services/db/migrations/**`.
2. Add `@jsii.implements(ILocalBundling)` class `_LocalApiLambdaBundling` in `aiorg_stack.py` that installs `manylinux2014_x86_64` wheels for Python 3.12 (`sys.executable -m pip install --platform manylinux2014_x86_64 --implementation cp --python-version 3.12 --only-binary=:all:`) from `services/api/requirements.txt` (excluding `^pytest`) into `output_dir`, copies `services/api/code/` (excluding `tests`, `__pycache__`, `.pytest_cache`, `*.pyc`) and `services/db/migrations/`, and falls back cleanly to Docker `BundlingOptions` (with `environment={"PIP_CACHE_DIR": "/tmp/pip-cache"}` and excluding `services/api/code/tests`) if local bundling returns `False`.
3. Pass `asset_hash=_compute_api_lambda_asset_hash()` and `asset_hash_type=AssetHashType.CUSTOM` to `lambda_.Code.from_asset(str(_REPO_ROOT), ...)`.
4. Add helper `_add_bootstrap_live_alias(fn: lambda_.Function) -> lambda_.Alias` creating `lambda_.Version(fn, "BootstrapVersion", lambda_=fn, removal_policy=RemovalPolicy.RETAIN)` and `lambda_.Alias(fn, "Aliaslive", alias_name="live", version=bootstrap_version)` with `update_policy = None`, and replace `fn.add_alias("live")` on all 5 Lambdas (`website_form_lambda`, `api_lambda`, `worker_lambda`, `dispatcher_lambda`, `migrate_lambda`), keeping `live_alias.node.default_child.cfn_options.update_policy = None` after `LambdaDeploymentGroup` creation on `api_live` and `worker_live`.
**Why:** Prevents non-backend commits from rebuilding/redeploying Lambda functions, eliminates the 1.5 GB SAM Docker image pull during CI synthesis/deploy, preserves all 5 existing `*Aliaslive*` logical IDs in CloudFormation, stops `cdk deploy` (`--steps infra`) from moving `:live` before `schema` migrations run, and retains version `N-1` for rollback.
**Files:**
- `devops/prod/cdk/stacks/aiorg_stack.py` (modify)
**Test criteria:** `(cd devops/prod/cdk && AIORG_CDK_SKIP_BUNDLING_DEPS=1 npx --yes aws-cdk@2 synth --no-lookups >/dev/null)` succeeds and synthesizes all 5 `*Aliaslive*` resources and 5 retained `*BootstrapVersion*` resources. Do not write test files in this step.
**Depends on:** —
**Status:** ✅

### Step 1B (Impl Delegee) — Sync IAM Policies with Live AWS, Fix S3 Condition Keys & Add 5-Version Pruning to `bootstrap_iam.sh`
**What:**
1. Update `devops/prod/iam/provisioner-policy.json` to match live `aiorg-provisioner-inline` in AWS (`AssumeCdkBootstrapRoles` for `arn:aws:iam::371544405947:role/cdk-hnb659fds-*-371544405947-us-east-1`, `ssm:GetParameters` in `CdkBootstrapAndAssets`, `arn:aws:iam::371544405947:role/aiorg-scheduler` in `PassRuntimeLambdaRolesOnly`, and unconditional deny on `s3:DeleteBucketPublicAccessBlock` instead of the invalid `s3:PublicAccessBlockConfiguration` condition key).
2. Update `devops/prod/iam/deployer-policy.json` to match live `aiorg-deployer-inline` in AWS (`AllowDeployAndVerifySupportReads` for `cloudfront:ListDistributions`, `ec2:DescribeVpcs`, `ec2:DescribeNatGateways`, `rds:DescribeDBClusters`, `logs:DescribeLogGroups`, `cloudformation:DescribeStacks`, `cloudformation:ListStackResources`, `cloudformation:GetTemplate`; `s3:GetBucketPublicAccessBlock` and blob/log bucket ARNs in `PublishSpaObjectsAndVerifyBuckets`; `lambda:CreateAlias`, `lambda:GetFunctionConfiguration`, `codedeploy:ListApplications`, `codedeploy:ListDeploymentGroups`, and `aiorg-website-form-lambda*` in `PublishLambdaVersionsAndShiftLiveAliases`; unaliased + `:*` ARNs in `InvokeMigrateAndSmoke`; and specific mutating `rds:*`/`ec2:*` denies in `DenyInfraProvisioning`).
3. Update `devops/prod/iam/permissions-boundary.json` to include `sts:TagSession` alongside `sts:AssumeRole` in `AllowAiorgNamedAndCdkBootstrapResources` and replace the invalid `s3:x-amz-public-access-block-configuration` condition key in `DenyWeakenPublicAccess` with an unconditional deny on `s3:DeleteBucketPublicAccessBlock`.
4. Update `ensure_boundary_policy()` in `devops/prod/bootstrap_iam.sh` to prune the oldest non-default policy version(s) before calling `aws iam create-policy-version` when version count reaches 5, and update `devops/prod/iam/README.md`.
**Why:** Prevents future `bootstrap_iam.sh` runs from regressing live AWS IAM permissions or failing at the 5-version IAM managed policy limit, and eliminates broken S3 condition keys.
**Files:**
- `devops/prod/iam/provisioner-policy.json` (modify)
- `devops/prod/iam/deployer-policy.json` (modify)
- `devops/prod/iam/permissions-boundary.json` (modify)
- `devops/prod/bootstrap_iam.sh` (modify)
- `devops/prod/iam/README.md` (create)
**Test criteria:** `jq empty devops/prod/iam/*.json` and `bash -n devops/prod/bootstrap_iam.sh` exit `0`. Do not write test files in this step.
**Depends on:** —
**Status:** ✅

### Step 1C (Test Delegee) — Unit & Contract Tests for CDK Bundling, Retained `BootstrapVersion` `:live` Aliases & IAM Policies
**What:**
Extend `services/api/code/tests/test_cdk_stack_and_ci.py` to verify:
1. All 5 `AWS::Lambda::Version` resources in `AIOrgProdStack` have `DeletionPolicy == "Retain"` and `UpdateReplacePolicy == "Retain"` and fixed `BootstrapVersion` logical IDs, and all 5 `AWS::Lambda::Alias` resources have `Name == "live"`, preserve the exact logical IDs (`WebsiteFormLambdaAliaslive4DB2A4D1`, `ApiLambdaAliasliveB7267959`, `WorkerLambdaAliaslive897388FF`, `DispatcherLambdaAliaslive17EB043B`, `MigrateLambdaAliaslive28B65D93`), and have `UpdatePolicy` unset.
2. `_compute_api_lambda_asset_hash()` changes when `services/api/requirements.txt`, `services/api/code/`, or `services/db/migrations/` content changes, and does not change when `services/ui/`, `docs/`, or `services/api/code/tests/` changes; and `_LocalApiLambdaBundling` excludes `tests/` and `__pycache__/`.
3. `devops/prod/iam/provisioner-policy.json`, `devops/prod/iam/deployer-policy.json`, and `devops/prod/iam/permissions-boundary.json` parse as valid JSON, grant `sts:AssumeRole` on `cdk-hnb659fds-*`, allow `verify.sh` read actions without wildcard `rds:*`/`ec2:*` denies, contain no invalid `s3:PublicAccessBlockConfiguration` / `s3:x-amz-public-access-block-configuration` condition keys, and `devops/prod/bootstrap_iam.sh` prunes old non-default policy versions before `create-policy-version`.
**Why:** Objectively verifies Step 1A and Step 1B against the change contract.
**Files:**
- `services/api/code/tests/test_cdk_stack_and_ci.py` (modify)
**Test criteria:** `PYTHONPATH=services/api/code devops/prod/cdk/.venv/bin/pytest services/api/code/tests/test_cdk_stack_and_ci.py services/api/code/tests/test_devops_aws_runtime.py` passes with zero regressions.
**Depends on:** Step 1A, Step 1B
**Status:** ✅

---

## Phase 2 — `deploy.sh` Rollout Ordering, CodeDeploy AppSpec & Parallel Shift, GitHub Actions Caching/Node 24 SHAs & Dependabot Grouping

### Step 2A (Impl Delegee) — `deploy.sh` Step Ordering (`schema` Before `backend`), CodeDeploy AppSpec `CurrentVersion` Fix, Parallel Shifts & Single-Pass SPA Publish
**What:**
Update `devops/prod/deploy.sh`:
1. In `run_checks()`, remove the redundant `"$cdk_py" app.py` call before `npx --yes aws-cdk@2 synth --no-lookups` and pass `-c aws:cdk:bundling-stacks=[]` to `cdk synth --no-lookups`.
2. In `main()`, execute `if step_enabled schema; then run_schema; fi` **before** `if step_enabled backend; then run_backend_shift; fi`.
3. In `run_schema()`, publish the new version of `aiorg-migrate-lambda` (`migrate_ver="$(publish_lambda_version "aiorg-migrate-lambda")"`) and atomically update `aiorg-migrate-lambda:live` (`update_alias_atomic "aiorg-migrate-lambda" "$migrate_ver"`) before invoking `aiorg-migrate-lambda:live` (so current-commit migrations execute while `api`, `worker`, `dispatcher`, and `website-form` `:live` remain on `N-1`).
4. In `codedeploy_appspec()` and `shift_alias_codedeploy()`, pass `current_version` (`$prev`) and include `"CurrentVersion": str(current_version)` alongside `"TargetVersion": str(target_version)` in the AppSpec `Properties` object.
5. In `run_backend_shift()`, publish versions for `aiorg-api-lambda` and `aiorg-worker-lambda`, launch their `shift_alias` calls in parallel background jobs (`&`) and wait on both PIDs (failing closed if either fails), then atomically update `aiorg-dispatcher-lambda` and `aiorg-website-form-lambda` (and `aiorg-migrate-lambda` only if `! step_enabled schema`).
6. In `run_frontends()` and `publish_spa()`, cache `aws cloudfront list-distributions --output json` once per `run_frontends()` call, and skip `npm ci && npm run build` inside `publish_spa()` when `SKIP_SPA_BUILD=1` and `$service_dir/dist/index.html` already exists.
**Why:** Enforces `docs/devops_plan.md` §7.5/§7.6 (`schema` migrate runs before customer-facing `:live` shifts), fixes CodeDeploy AppSpec validation (`CurrentVersion`), halves CodeDeploy shift time via parallel shifts, and avoids redundant CloudFront list calls and duplicate SPA builds.
**Files:**
- `devops/prod/deploy.sh` (modify)
**Test criteria:** `bash -n devops/prod/deploy.sh` exits `0`; `./devops/prod/deploy.sh --dry-run` runs `Step 3: schema` before `Step 4: backend rolling shift`. Do not write test files in this step.
**Depends on:** Step 1C
**Status:** ✅

### Step 2B (Impl Delegee) — GitHub Actions Node 24 SHAs, `npm`/`pip` Caching, Parallel Build Gates, Dependabot Grouping & Docs Sync
**What:**
1. Update `.github/workflows/pr-checks.yml` and `.github/workflows/deploy.yml`:
   - Upgrade all action pins to Node 24 40-char commit SHAs:
     - `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` (`# v7.0.1`)
     - `actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` (`# v7.2.0`)
     - `actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` (`# v7.1.0`)
     - `aws-actions/configure-aws-credentials@789683517d297d8e6dae7a179e3ab5483a61a739` (`# v6.3.3`)
   - Remove the redundant `devops/prod/cdk/.venv/bin/python devops/prod/cdk/app.py` line before `cdk synth --no-lookups` and pass `-c aws:cdk:bundling-stacks=[]` to `cdk synth --no-lookups` in `pr-checks.yml` (`cdk-synth`) and `deploy.yml` (`gates`).
   - In `.github/workflows/deploy.yml`, configure `cache: npm` (`cache-dependency-path` for `services/ui/code/package-lock.json`, `services/website/code/package-lock.json`, `services/backoffice/code/package-lock.json`) and `cache: pip` (`cache-dependency-path` for `services/api/requirements.txt`, `devops/prod/cdk/requirements.txt`) on both `gates` and `deploy`, and run the 3 SPA builds in parallel in `gates`.
2. Update `.github/dependabot.yml` to add `groups:` (`dependencies: { patterns: ["*"] }`) for all 5 ecosystems (`services/api`, `devops/prod/cdk`, `services/ui/code`, `services/website/code`, `services/backoffice/code`).
3. Update `docs/devops_plan.md` to document the retained `BootstrapVersion` `:live` alias pattern, scoped CDK bundling, and `run_schema`-before-`run_backend_shift` rollout order.
**Why:** Eliminates Node 20 deprecation warnings on GitHub Actions, enables npm and pip dependency caching across `deploy.yml`, prevents duplicate `cdk synth` Docker bundling, and stops Dependabot from opening 20 ungrouped PRs every week.
**Files:**
- `.github/workflows/pr-checks.yml` (modify)
- `.github/workflows/deploy.yml` (modify)
- `.github/dependabot.yml` (modify)
- `docs/devops_plan.md` (modify)
**Test criteria:** Workflow YAML files parse cleanly and contain only 40-char Node 24 action SHAs. Do not write test files in this step.
**Depends on:** Step 2A
**Status:** ✅

### Step 2C (Test Delegee) — Spec-Driven Tests for `deploy.sh`, GitHub Workflows & Dependabot Grouping
**What:**
Extend `services/api/code/tests/test_cdk_stack_and_ci.py` to verify:
1. `devops/prod/deploy.sh` invokes `run_schema` before `run_backend_shift` in `main()`, publishes and updates `aiorg-migrate-lambda:live` inside `run_schema()`, generates CodeDeploy AppSpec JSON containing both `CurrentVersion` and `TargetVersion`, and passes `bash -n` on `deploy.sh`, `verify.sh`, and `bootstrap_iam.sh`.
2. `.github/workflows/pr-checks.yml` and `.github/workflows/deploy.yml` use only 40-char Node 24 action SHAs (none of the deprecated Node 20 SHAs `11bd7190...`, `49933ea5...`, `a26af69b...`, `e3dd6a42...`), enable `cache: npm` and `cache: pip` in `deploy.yml`, and do not invoke `app.py` twice in `cdk synth`.
3. `.github/dependabot.yml` defines `groups:` for all 5 package ecosystems.
**Why:** Objectively verifies Step 2A and Step 2B against the change contract.
**Files:**
- `services/api/code/tests/test_cdk_stack_and_ci.py` (modify)
**Test criteria:** `PYTHONPATH=services/api/code devops/prod/cdk/.venv/bin/pytest services/api/code/tests/test_cdk_stack_and_ci.py services/api/code/tests/test_devops_aws_runtime.py` and `python3 ~/.claude/templates/validate_touch_list.py` pass with zero errors.
**Depends on:** Step 2B
**Status:** ✅
