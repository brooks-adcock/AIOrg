# AIOrg production IAM policies

JSON in this directory defines inline policies and the account permissions boundary for `aiorg-provisioning-supervisor`, `aiorg-provisioner`, and `aiorg-deployer`. Apply them with `../bootstrap_iam.sh` (human SSO).

## Source of truth

`provisioner-policy.json` and `deployer-policy.json` are kept in sync with the live inline policies on `aiorg-provisioner` and `aiorg-deployer` in AWS (`aiorg-provisioner-inline`, `aiorg-deployer-inline`). After editing those files, run `../bootstrap_iam.sh` so AWS matches the repo.

`permissions-boundary.json` is uploaded as the managed policy `aiorg-permissions-boundary` on each bootstrap run.

## Boundary version pruning

IAM allows at most five versions per managed policy. When `aiorg-permissions-boundary` already exists, `ensure_boundary_policy()` in `bootstrap_iam.sh` lists versions once and deletes the oldest **non-default** version(s) to leave room before `aws iam create-policy-version --set-as-default`, preventing `LimitExceededException`.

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
