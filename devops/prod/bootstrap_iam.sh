#!/usr/bin/env bash
# One-time human SSO bootstrap for AIOrg IAM roles and account CloudTrail.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
IAM_DIR="$SCRIPT_DIR/iam"
ACCOUNT_ID="${AWS_ACCOUNT_ID:-371544405947}"
REGION="${AWS_REGION:-us-east-1}"
BOUNDARY_ARN="arn:aws:iam::${ACCOUNT_ID}:policy/aiorg-permissions-boundary"
TRUST_JSON="$IAM_DIR/trust-policies.json"

WIDEN=0
if [[ "${1:-}" == "--widen" ]]; then
  WIDEN=1
fi

require_aws() {
  if ! aws sts get-caller-identity --region "$REGION" >/dev/null 2>&1; then
    echo "AWS credentials required (SSO login)." >&2
    exit 1
  fi
}

trust_for() {
  python3 -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))[sys.argv[2]]))' "$TRUST_JSON" "$1"
}

ensure_boundary_policy() {
  if ! aws iam get-policy --policy-arn "$BOUNDARY_ARN" >/dev/null 2>&1; then
    aws iam create-policy \
      --policy-name "aiorg-permissions-boundary" \
      --path "/" \
      --policy-document "file://${IAM_DIR}/permissions-boundary.json" \
      --tags Key=Project,Value=aiorg >/dev/null
    echo "Created permissions boundary policy ${BOUNDARY_ARN}"
    return
  fi

  local versions_to_delete
  versions_to_delete="$(aws iam list-policy-versions \
    --policy-arn "$BOUNDARY_ARN" \
    --output json | python3 -c '
import json, sys
versions = json.load(sys.stdin)["Versions"]
excess = len(versions) - 4
if excess <= 0:
    sys.exit(0)
non_default = sorted(
    (v for v in versions if not v["IsDefaultVersion"]),
    key=lambda v: v["CreateDate"],
)
if len(non_default) < excess:
    sys.exit(1)
for v in non_default[:excess]:
    print(v["VersionId"])
')"
  local vid
  while IFS= read -r vid; do
    [[ -z "$vid" ]] && continue
    aws iam delete-policy-version \
      --policy-arn "$BOUNDARY_ARN" \
      --version-id "$vid" >/dev/null
  done <<<"$versions_to_delete"

  local version_id
  version_id="$(aws iam create-policy-version \
    --policy-arn "$BOUNDARY_ARN" \
    --policy-document "file://${IAM_DIR}/permissions-boundary.json" \
    --set-as-default \
    --query 'PolicyVersion.VersionId' \
    --output text)"
  echo "Updated permissions boundary version ${version_id}"
}

upsert_role() {
  local role_name="$1"
  local trust_doc="$2"
  local inline_policy_file="$3"

  if aws iam get-role --role-name "$role_name" >/dev/null 2>&1; then
    aws iam update-assume-role-policy \
      --role-name "$role_name" \
      --policy-document "$trust_doc" >/dev/null
  else
    aws iam create-role \
      --role-name "$role_name" \
      --assume-role-policy-document "$trust_doc" \
      --permissions-boundary "$BOUNDARY_ARN" \
      --tags Key=Project,Value=aiorg >/dev/null
  fi

  aws iam put-role-policy \
    --role-name "$role_name" \
    --policy-name "${role_name}-inline" \
    --policy-document "file://${inline_policy_file}" >/dev/null
  echo "Role ${role_name} updated"
}

ensure_roles() {
  upsert_role "aiorg-provisioning-supervisor" \
    "$(trust_for aiorg-provisioning-supervisor)" \
    "$IAM_DIR/supervisor-policy.json"
  upsert_role "aiorg-provisioner" \
    "$(trust_for aiorg-provisioner)" \
    "$IAM_DIR/provisioner-policy.json"
  upsert_role "aiorg-deployer" \
    "$(trust_for aiorg-deployer)" \
    "$IAM_DIR/deployer-policy.json"
}

widen_policies() {
  echo "Refreshing provisioner/deployer inline policies (--widen)..."
  aws iam put-role-policy \
    --role-name "aiorg-provisioner" \
    --policy-name "aiorg-provisioner-inline" \
    --policy-document "file://${IAM_DIR}/provisioner-policy.json" >/dev/null
  aws iam put-role-policy \
    --role-name "aiorg-deployer" \
    --policy-name "aiorg-deployer-inline" \
    --policy-document "file://${IAM_DIR}/deployer-policy.json" >/dev/null
  echo "Provisioner and deployer inline policies refreshed"
}

ensure_cloudtrail() {
  if aws cloudtrail describe-trails --region "$REGION" \
    --query 'trailList[?IsMultiRegionTrail==`true`].Name' --output text | grep -q .; then
    echo "Multi-region CloudTrail already present; skipping creation"
    return
  fi

  local trail_name="aiorg-account-trail"
  local bucket="aiorg-cloudtrail-logs-${ACCOUNT_ID}"
  if ! aws s3api head-bucket --bucket "$bucket" 2>/dev/null; then
    aws s3api create-bucket --bucket "$bucket" --region "$REGION" >/dev/null
    aws s3api put-bucket-versioning \
      --bucket "$bucket" \
      --versioning-configuration Status=Enabled >/dev/null
    aws s3api put-public-access-block \
      --bucket "$bucket" \
      --public-access-block-configuration \
      BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true >/dev/null
    aws s3api put-bucket-encryption \
      --bucket "$bucket" \
      --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}' >/dev/null
    aws s3api put-bucket-lifecycle-configuration \
      --bucket "$bucket" \
      --lifecycle-configuration '{"Rules":[{"ID":"expire-365d","Status":"Enabled","Expiration":{"Days":365}}]}' >/dev/null
  fi

  local trail_arn="arn:aws:cloudtrail:${REGION}:${ACCOUNT_ID}:trail/${trail_name}"
  aws s3api put-bucket-policy \
    --bucket "$bucket" \
    --policy "$(
      BUCKET="$bucket" ACCOUNT_ID="$ACCOUNT_ID" TRAIL_ARN="$trail_arn" python3 <<'PY'
import json, os
bucket, account_id, trail_arn = os.environ["BUCKET"], os.environ["ACCOUNT_ID"], os.environ["TRAIL_ARN"]
print(json.dumps({
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AWSCloudTrailAclCheck",
      "Effect": "Allow",
      "Principal": {"Service": "cloudtrail.amazonaws.com"},
      "Action": "s3:GetBucketAcl",
      "Resource": f"arn:aws:s3:::{bucket}",
      "Condition": {"StringEquals": {"AWS:SourceArn": trail_arn}},
    },
    {
      "Sid": "AWSCloudTrailWrite",
      "Effect": "Allow",
      "Principal": {"Service": "cloudtrail.amazonaws.com"},
      "Action": "s3:PutObject",
      "Resource": f"arn:aws:s3:::{bucket}/AWSLogs/{account_id}/*",
      "Condition": {
        "StringEquals": {
          "s3:x-amz-acl": "bucket-owner-full-control",
          "AWS:SourceArn": trail_arn,
        }
      },
    },
  ],
}))
PY
    )" >/dev/null

  aws cloudtrail create-trail \
    --name "$trail_name" \
    --s3-bucket-name "$bucket" \
    --is-multi-region-trail \
    --include-global-service-events >/dev/null
  aws cloudtrail start-logging --name "$trail_name" --region "$REGION" >/dev/null
  echo "Enabled multi-region CloudTrail ${trail_name} -> s3://${bucket}"
}

main() {
  require_aws
  ensure_boundary_policy
  ensure_roles
  if [[ "$WIDEN" -eq 1 ]]; then
    widen_policies
  fi
  ensure_cloudtrail
}

main "$@"