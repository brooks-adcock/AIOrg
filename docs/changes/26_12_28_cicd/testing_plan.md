# Testing Plan

**Branch:** `26_12_28_cicd`
**Created:** `2026-12-28`

> **Hard Delegation Rule:** Implementation delegees (`Impl Delegee`) **never** write or edit test files (`tests/*`, `e2e/*`, `*.spec.ts`, `test_*.py`). Dedicated spec-driven test delegees (`Test Delegee`) author unit and contract tests directly from `approach.md`, `plan.md`, and `change_contract.json`.

---

## New & Extended Tests to Write

| Test Suite / File | Step | What it Verifies |
|-------------------|------|------------------|
| `services/api/code/tests/test_cdk_stack_and_ci.py` | Step 1C (`Test Delegee`) | 1. **Retained Bootstrap Versions & Stable `:live` Alias Logical IDs:** All 5 `AWS::Lambda::Version` resources in `AIOrgProdStack` have `DeletionPolicy == "Retain"` and `UpdateReplacePolicy == "Retain"` and fixed `BootstrapVersion` logical IDs (no hash-rotated `CurrentVersion`), and all 5 `AWS::Lambda::Alias` resources have `Name == "live"`, preserve the exact logical IDs (`WebsiteFormLambdaAliaslive4DB2A4D1`, `ApiLambdaAliasliveB7267959`, `WorkerLambdaAliaslive897388FF`, `DispatcherLambdaAliaslive17EB043B`, `MigrateLambdaAliaslive28B65D93`), and have `UpdatePolicy` unset.<br>2. **Scoped Lambda Asset Hash & Local Bundling:** `_compute_api_lambda_asset_hash()` changes when `services/api/requirements.txt`, `services/api/code/app.py`, or `services/db/migrations/` changes, and remains invariant when `services/ui/`, `docs/`, or `services/api/code/tests/` changes; local bundling copies `services/api/code` and `services/db/migrations` while excluding `tests/` and `__pycache__/`.<br>3. **IAM Policy & Bootstrap Script Guardrails:** `devops/prod/iam/provisioner-policy.json`, `devops/prod/iam/deployer-policy.json`, and `devops/prod/iam/permissions-boundary.json` parse as valid JSON, grant `sts:AssumeRole` on `cdk-hnb659fds-*`, grant `verify.sh` read actions (`ec2:DescribeVpcs`, `ec2:DescribeNatGateways`, `rds:DescribeDBClusters`, `cloudfront:ListDistributions`, `s3:GetBucketPublicAccessBlock`, `logs:DescribeLogGroups`) without wildcard `rds:*`/`ec2:*` denies, contain no invalid `s3:PublicAccessBlockConfiguration` / `s3:x-amz-public-access-block-configuration` condition keys, and `devops/prod/bootstrap_iam.sh` prunes old non-default policy versions before `create-policy-version`. |
| `services/api/code/tests/test_cdk_stack_and_ci.py` | Step 2C (`Test Delegee`) | 1. **`deploy.sh` Step Ordering & CodeDeploy AppSpec:** `main()` in `devops/prod/deploy.sh` invokes `run_schema` before `run_backend_shift`, `run_schema` publishes and shifts `aiorg-migrate-lambda:live` before invoking `aiorg-migrate-lambda:live`, `codedeploy_appspec` produces valid JSON containing both `CurrentVersion` and `TargetVersion`, and `bash -n` succeeds on `devops/prod/deploy.sh`, `devops/prod/verify.sh`, and `devops/prod/bootstrap_iam.sh`.<br>2. **GitHub Workflows Node 24 SHAs & Caching:** `.github/workflows/pr-checks.yml` and `.github/workflows/deploy.yml` pin all `uses:` lines to 40-char commit SHAs, contain none of the deprecated Node 20 SHAs (`11bd71901bbe5b1630ceea73d27597364c9af683`, `49933ea5288caeca8642d1e84afbd3f7d6820020`, `a26af69be951a213d495a4c3e4e4022e16d87065`, `e3dd6a429d7300a6a4c196c26e071d42e0343502`), configure `cache: npm` and `cache: pip` in `deploy.yml`, and do not redundantly run `python devops/prod/cdk/app.py` before `cdk synth`.<br>3. **Dependabot Grouping:** `.github/dependabot.yml` defines a `groups:` block for all 5 package ecosystems. |

---

## Existing Tests to Verify

| Test File | Why It Could Break |
|-----------|--------------------|
| `services/api/code/tests/test_cdk_stack_and_ci.py` | Asserts `AIOrgStack` resource counts, S3 public access blocks, CloudFront distributions, 0 NAT gateways, Aurora Data API/backup posture, 5 Lambdas + `:live` aliases + CodeDeploy groups, and workflow SHA-pinning. |
| `services/api/code/tests/test_devops_aws_runtime.py` | Asserts `AIOrgStack` IAM permissions, Lambda handlers, RDS Data API adapter, and `deploy.sh`/`verify.sh` contracts. |

---

## Invariant Tests

| Invariant | How It Is Verified |
|-----------|--------------------|
| Implementation delegees never write or edit test files; separate spec-driven test delegees write tests from the spec | Enforced by step boundaries in `plan.md`: `Impl Delegee` steps (1A, 1B, 2A, 2B) exclude `services/api/code/tests/*`; `Test Delegee` steps (1C, 2C) author all test changes. |
| All GitHub Actions `uses:` lines are pinned to 40-character commit SHAs and workflows never contain static AWS keys or `dcli` invocations | Verified by `TestGithubWorkflows` in `services/api/code/tests/test_cdk_stack_and_ci.py`. |
| All 5 S3 buckets remain private with `PublicAccessBlockConfiguration` enabled, NAT Gateway count remains 0, and all 5 Lambdas remain outside the VPC | Verified by `TestAIOrgCdkStack` in `services/api/code/tests/test_cdk_stack_and_ci.py` and `test_devops_aws_runtime.py`. |
| CloudFormation logical IDs for all 5 `AWS::Lambda::Alias` resources (`*Aliaslive*`) are preserved | Verified by `test_five_lambdas_live_aliases_and_codedeploy` in `services/api/code/tests/test_cdk_stack_and_ci.py`. |

---

## Test Commands

```bash
# Run CDK synthesis & CI/DevOps guardrail tests via CDK venv or API container
PYTHONPATH=services/api/code devops/prod/cdk/.venv/bin/pytest \
  services/api/code/tests/test_cdk_stack_and_ci.py \
  services/api/code/tests/test_devops_aws_runtime.py

# Shell syntax check on all prod scripts
bash -n devops/prod/deploy.sh devops/prod/verify.sh devops/prod/bootstrap_iam.sh

# CDK synthesis check (no Docker bundling needed for template synth)
(cd devops/prod/cdk && AIORG_CDK_SKIP_BUNDLING_DEPS=1 npx --yes aws-cdk@2 synth --no-lookups >/dev/null)

# Touch-list contract validation
python3 ~/.claude/templates/validate_touch_list.py
```
