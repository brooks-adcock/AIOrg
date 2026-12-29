# Notes

**Branch:** `26_12_28_cicd`
**Created:** `2026-12-28`

## Live AWS vs. Committed Repo State Verified (2026-12-28)

- Inspected live IAM roles (`aiorg-provisioner`, `aiorg-deployer`, `aiorg-provisioning-supervisor`) and `aiorg-permissions-boundary` (`v7`) in AWS account `371544405947` via `user-aws-mcp`:
  - Live `aiorg-provisioner-inline` already includes `AssumeCdkBootstrapRoles` (`sts:AssumeRole`, `sts:TagSession` on `arn:aws:iam::371544405947:role/cdk-hnb659fds-*-371544405947-us-east-1`).
  - Live `aiorg-deployer-inline` already includes `AllowDeployAndVerifySupportReads` (`cloudfront:ListDistributions`, `ec2:DescribeVpcs`, `ec2:DescribeNatGateways`, `rds:DescribeDBClusters`, `logs:DescribeLogGroups`, `cloudformation:DescribeStacks`, `cloudformation:ListStackResources`, `cloudformation:GetTemplate`), `s3:GetBucketPublicAccessBlock`, `lambda:CreateAlias`, `lambda:GetFunctionConfiguration`, `codedeploy:ListApplications`, `codedeploy:ListDeploymentGroups`, `aiorg-website-form-lambda*`, and narrowed `rds:Create*`/`ec2:Create*` denies.
  - Because those live policies are already active in AWS, all fixes on this branch take effect immediately on PR merge to `main` without requiring a manual `bootstrap_iam.sh` run beforehand.
- Inspected live `AIOrgProdStack` CloudFormation template and Lambda versions:
  - Currently each Lambda has only `["$LATEST", "14"]` (or `["$LATEST", "7"]` for `aiorg-website-form-lambda`) because `fn.add_alias("live")` used `fn.current_version` without `RemovalPolicy.RETAIN`.
  - Replacing `fn.add_alias("live")` with `_add_bootstrap_live_alias(fn)` (`lambda_.Version(fn, "BootstrapVersion", lambda_=fn, removal_policy=RemovalPolicy.RETAIN)` + `lambda_.Alias(fn, "Aliaslive", alias_name="live", version=bootstrap_version)`) preserves the exact existing `*Aliaslive*` logical IDs (`WebsiteFormLambdaAliaslive4DB2A4D1`, `ApiLambdaAliasliveB7267959`, `WorkerLambdaAliaslive897388FF`, `DispatcherLambdaAliaslive17EB043B`, `MigrateLambdaAliaslive28B65D93`).
