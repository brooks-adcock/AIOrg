#!/bin/bash
set -euo pipefail

PROD_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$PROD_DIR/../.." && pwd)"

HTTP_ONLY=0
AWS_ONLY=0

usage() {
  cat <<'EOF'
Usage: devops/prod/verify.sh [--http-only] [--aws-only]

Post-deploy verification for AIOrg production (account 371544405947, us-east-1).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --http-only)
      HTTP_ONLY=1
      shift
      ;;
    --aws-only)
      AWS_ONLY=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$HTTP_ONLY" -eq 1 && "$AWS_ONLY" -eq 1 ]]; then
  echo "Cannot use --http-only and --aws-only together" >&2
  exit 2
fi

RUN_HTTP=1
RUN_AWS=1
if [[ "$HTTP_ONLY" -eq 1 ]]; then
  RUN_AWS=0
fi
if [[ "$AWS_ONLY" -eq 1 ]]; then
  RUN_HTTP=0
fi

AWS_REGION="${AWS_REGION:-us-east-1}"
AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-371544405947}"

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing required command: $1" >&2
    exit 1
  fi
}

curl_check_status() {
  local url="$1"
  local expected="$2"
  local code
  code="$(curl -sS -o /dev/null -w '%{http_code}' "$url")"
  if [[ "$code" != "$expected" ]]; then
    echo "HTTP $url expected $expected got $code" >&2
    return 1
  fi
  echo "OK $url -> $code"
}

curl_check_security_headers() {
  local url="$1"
  local headers
  headers="$(curl -sS -D - -o /dev/null "$url")"
  if ! grep -qi '^strict-transport-security:' <<<"$headers"; then
    echo "Missing Strict-Transport-Security on $url" >&2
    return 1
  fi
  if ! grep -qi '^x-content-type-options:' <<<"$headers"; then
    echo "Missing X-Content-Type-Options on $url" >&2
    return 1
  fi
  echo "OK security headers $url"
}

verify_http() {
  require_cmd curl

  curl_check_status "https://api.aiorg.ceptionlabs.ai/healthz" 200
  curl_check_status "https://api.aiorg.ceptionlabs.ai/v1/health" 200

  local spa_hosts=(
    "https://aiorg.ceptionlabs.ai"
    "https://app.aiorg.ceptionlabs.ai"
    "https://backoffice.aiorg.ceptionlabs.ai"
  )
  local host
  for host in "${spa_hosts[@]}"; do
    curl_check_status "$host" 200
    curl_check_security_headers "$host"
    curl_check_status "${host}/assets/does-not-exist-404-check.js" 404
  done

  local form_code
  form_code="$(curl -sS -o /dev/null -w '%{http_code}' \
    -X POST "https://aiorg.ceptionlabs.ai/api/form_request" \
    -H 'Content-Type: application/json' \
    -d '{}')"
  if [[ "$form_code" != "400" && "$form_code" != "503" ]]; then
    echo "POST /api/form_request expected 400 or 503, got $form_code" >&2
    return 1
  fi
  echo "OK POST /api/form_request -> $form_code"
}

verify_aws() {
  require_cmd aws
  require_cmd jq

  local vpc_id
  vpc_id="$(aws ec2 describe-vpcs \
    --region "$AWS_REGION" \
    --filters "Name=tag:Name,Values=DatabaseVpc,AIOrgProdStack/DatabaseVpc" \
    --query 'Vpcs[0].VpcId' \
    --output text)"
  if [[ -z "$vpc_id" || "$vpc_id" == "None" ]]; then
    echo "Could not find VPC DatabaseVpc" >&2
    return 1
  fi

  local nat_count
  nat_count="$(aws ec2 describe-nat-gateways \
    --region "$AWS_REGION" \
    --filter "Name=vpc-id,Values=$vpc_id" "Name=state,Values=available,pending" \
    --query 'length(NatGateways)' \
    --output text)"
  if [[ "$nat_count" != "0" ]]; then
    echo "Expected 0 NAT gateways in DatabaseVpc, found $nat_count" >&2
    return 1
  fi
  echo "OK DatabaseVpc NAT gateway count = 0"

  local cluster_id
  cluster_id="$(aws rds describe-db-clusters \
    --region "$AWS_REGION" \
    --query "DBClusters[?contains(DBClusterIdentifier, 'aiorg')].DBClusterIdentifier | [0]" \
    --output text)"
  if [[ -z "$cluster_id" || "$cluster_id" == "None" ]]; then
    cluster_id="$(aws rds describe-db-clusters \
      --region "$AWS_REGION" \
      --query "DBClusters[?TagList[?Key=='Project' && Value=='aiorg']].DBClusterIdentifier | [0]" \
      --output text 2>/dev/null || true)"
  fi
  if [[ -z "$cluster_id" || "$cluster_id" == "None" ]]; then
    echo "Could not find Aurora cluster for AIOrg" >&2
    return 1
  fi

  local cluster_json
  cluster_json="$(aws rds describe-db-clusters \
    --region "$AWS_REGION" \
    --db-cluster-identifier "$cluster_id" \
    --output json)"
  local http_endpoint public accessible deletion_protection backup_days
  http_endpoint="$(jq -r '.DBClusters[0].HttpEndpointEnabled' <<<"$cluster_json")"
  public="$(jq -r '.DBClusters[0].PubliclyAccessible // false' <<<"$cluster_json")"
  deletion_protection="$(jq -r '.DBClusters[0].DeletionProtection' <<<"$cluster_json")"
  backup_days="$(jq -r '.DBClusters[0].BackupRetentionPeriod' <<<"$cluster_json")"

  if [[ "$http_endpoint" != "true" ]]; then
    echo "Aurora HttpEndpointEnabled must be true" >&2
    return 1
  fi
  if [[ "$public" == "true" ]]; then
    echo "Aurora must not be publicly accessible" >&2
    return 1
  fi
  if [[ "$deletion_protection" != "true" ]]; then
    echo "Aurora deletion protection must be enabled" >&2
    return 1
  fi
  if [[ "$backup_days" -lt 7 ]]; then
    echo "Aurora backup retention must be >= 7 days (got $backup_days)" >&2
    return 1
  fi
  echo "OK Aurora cluster $cluster_id posture"

  local buckets=(
    "aiorg-website-prod-${AWS_ACCOUNT_ID}"
    "aiorg-ui-prod-${AWS_ACCOUNT_ID}"
    "aiorg-backoffice-prod-${AWS_ACCOUNT_ID}"
    "aiorg-blobs-prod-${AWS_ACCOUNT_ID}"
    "aiorg-logs-prod-${AWS_ACCOUNT_ID}"
  )
  local bucket
  for bucket in "${buckets[@]}"; do
    local pab
    pab="$(aws s3api get-public-access-block --bucket "$bucket" --output json 2>/dev/null || true)"
    if [[ -z "$pab" ]]; then
      echo "Missing public access block on bucket $bucket" >&2
      return 1
    fi
    for key in BlockPublicAcls IgnorePublicAcls BlockPublicPolicy RestrictPublicBuckets; do
      local val
      val="$(jq -r ".PublicAccessBlockConfiguration.$key" <<<"$pab")"
      if [[ "$val" != "true" ]]; then
        echo "Bucket $bucket $key must be true (got $val)" >&2
        return 1
      fi
    done
    echo "OK S3 public access block $bucket"
  done

  local lambdas=(
    aiorg-api-lambda
    aiorg-worker-lambda
    aiorg-dispatcher-lambda
    aiorg-migrate-lambda
    aiorg-website-form-lambda
    aiorg-chat-events-auth-lambda
  )
  local fn
  for fn in "${lambdas[@]}"; do
    local vpc_id_fn
    vpc_id_fn="$(aws lambda get-function-configuration \
      --region "$AWS_REGION" \
      --function-name "$fn" \
      --query 'VpcConfig.VpcId' \
      --output text 2>/dev/null || echo "")"
    if [[ -n "$vpc_id_fn" && "$vpc_id_fn" != "None" ]]; then
      echo "Lambda $fn must not be in a VPC (VpcId=$vpc_id_fn)" >&2
      return 1
    fi
    echo "OK Lambda $fn not in VPC"
  done

  local chat_events_api_id
  chat_events_api_id="$(aws appsync list-apis \
    --region "$AWS_REGION" \
    --query "apis[?name=='aiorg-prod-chat-events'].apiId | [0]" \
    --output text)"
  if [[ -z "$chat_events_api_id" || "$chat_events_api_id" == "None" ]]; then
    echo "AppSync Events API aiorg-prod-chat-events not found" >&2
    return 1
  fi
  echo "OK AppSync Events API aiorg-prod-chat-events ($chat_events_api_id)"

  local retention
  retention="$(aws logs describe-log-groups \
    --region "$AWS_REGION" \
    --log-group-name-prefix aiorg-prod-security-audit \
    --query "logGroups[?logGroupName=='aiorg-prod-security-audit'].retentionInDays | [0]" \
    --output text)"
  if [[ -z "$retention" || "$retention" == "None" || "$retention" != "365" ]]; then
    echo "Log group aiorg-prod-security-audit retention must be 365 days (got $retention)" >&2
    return 1
  fi
  echo "OK log group aiorg-prod-security-audit retention 365"
}

main() {
  if [[ "$RUN_HTTP" -eq 1 ]]; then
    echo "=== HTTP verification ==="
    verify_http || exit 1
  fi
  if [[ "$RUN_AWS" -eq 1 ]]; then
    echo "=== AWS verification ==="
    verify_aws || exit 1
  fi
  echo "All requested verification checks passed."
}

main "$@"