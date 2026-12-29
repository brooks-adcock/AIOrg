# AIOrg production IAM policies

JSON in this directory defines inline policies and the account permissions boundary for `aiorg-provisioning-supervisor`, `aiorg-provisioner`, and `aiorg-deployer`. Apply them with `../bootstrap_iam.sh` (human SSO); use `--widen` to refresh provisioner and deployer inline policies without recreating roles.

## Source of truth

`provisioner-policy.json` and `deployer-policy.json` are kept in sync with the live inline policies on `aiorg-provisioner` and `aiorg-deployer` in AWS (`aiorg-provisioner-inline`, `aiorg-deployer-inline`). After editing those files, run `bootstrap_iam.sh --widen` (or a full bootstrap) so AWS matches the repo.

`permissions-boundary.json` is uploaded as the managed policy `aiorg-permissions-boundary` on each bootstrap run.

## Boundary version pruning

IAM allows at most five versions per managed policy. In `ensure_boundary_policy()`, `bootstrap_iam.sh` lists policy versions; when the count is already five, it deletes the oldest **non-default** version(s) before `aws iam create-policy-version --set-as-default`, so bootstrap does not fail with `LimitExceededException`.

## Files

| File | Role / use |
|------|------------|
| `trust-policies.json` | Assume-role trust documents per role name |
| `supervisor-policy.json` | `aiorg-provisioning-supervisor` inline policy |
| `provisioner-policy.json` | `aiorg-provisioner` inline policy (CDK / infra) |
| `deployer-policy.json` | `aiorg-deployer` inline policy (app deploy + verify reads) |
| `permissions-boundary.json` | Permissions boundary on all three roles |

Validate JSON after edits:

```bash
jq empty devops/prod/iam/*.json
bash -n devops/prod/bootstrap_iam.sh
```