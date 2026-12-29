#!/bin/bash
set -euo pipefail

PROD_DIR="$(cd "$(dirname "$0")" && pwd)"
DEVOPS_DIR="$(cd "$PROD_DIR/.." && pwd)"
REPO_ROOT="$(cd "$PROD_DIR/../.." && pwd)"
CDK_DIR="$PROD_DIR/cdk"
VERIFY_SH="$PROD_DIR/verify.sh"

DRY_RUN=0
SKIP_CHECKS=0
VERIFY_ONLY=0
INITIAL_DEPLOY=0
SYNC_SECRETS=0
REESTABLISH_DOGFOOD=0
DEPLOY_STEPS="checks,infra,schema,backend,frontends,verify"

AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-371544405947}"
AWS_REGION="${AWS_REGION:-us-east-1}"
CDK_STACK_NAME="${CDK_STACK_NAME:-AIOrgProdStack}"

LAMBDA_FUNCTIONS=(
  aiorg-api-lambda
  aiorg-worker-lambda
  aiorg-dispatcher-lambda
  aiorg-migrate-lambda
  aiorg-website-form-lambda
)
CODEDEPLOY_LINEAR="CodeDeployDefault.LambdaLinear10PercentEvery1Minute"
CF_DISTRIBUTIONS_JSON=""

usage() {
  cat <<'EOF'
Usage: devops/prod/deploy.sh [options]

Options:
  --dry-run        Run cdk diff instead of deploy; skip mutating rollout steps
  --skip-checks    Skip lint/build/test/cdk synth (CI may run these separately)
  --verify-only    Run devops/prod/verify.sh only
  --initial        Atomic alias update for API/Worker (:live) instead of CodeDeploy
  --sync-secrets   Resolve dl:// refs via devops/resolve_secrets.sh prod (local only)
  --reestablish-dogfood
                   Invoke migrate lambda with reestablish_dogfood payload after schema step
  --steps LIST     Comma-separated subset: checks,infra,schema,backend,frontends,verify
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --skip-checks) SKIP_CHECKS=1; shift ;;
    --verify-only) VERIFY_ONLY=1; DEPLOY_STEPS="verify"; shift ;;
    --initial) INITIAL_DEPLOY=1; shift ;;
    --sync-secrets) SYNC_SECRETS=1; shift ;;
    --reestablish-dogfood) REESTABLISH_DOGFOOD=1; shift ;;
    --steps)
      DEPLOY_STEPS="${2:-}"
      shift 2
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

step_enabled() {
  local name="$1"
  [[ ",$DEPLOY_STEPS," == *",$name,"* ]]
}

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing required command: $1" >&2
    exit 1
  fi
}

run_cdk() {
  if type -P cdk >/dev/null 2>&1; then
    command cdk "$@"
  else
    require_cmd npx
    npx --yes aws-cdk "$@"
  fi
}

load_env_file() {
  local env_file="$PROD_DIR/.env"
  [[ -f "$env_file" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%%#*}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" ]] && continue
    [[ "$line" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]] || continue
    local key="${line%%=*}"
    local value="${line#*=}"
    if [[ "$value" =~ ^dl:// ]]; then
      continue
    fi
    if [[ "$value" =~ ^\{\{[[:space:]]*dl:// ]]; then
      continue
    fi
    export "$key=$value"
  done <"$env_file"
}

load_environment() {
  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
    load_env_file
    export AWS_REGION AWS_ACCOUNT_ID CDK_STACK_NAME
    return
  fi
  load_env_file
  if [[ "$SYNC_SECRETS" -eq 1 ]]; then
    if resolved_exports="$("$DEVOPS_DIR/resolve_secrets.sh" prod)"; then
      eval "$resolved_exports"
      unset resolved_exports
    else
      echo "Failed to resolve prod secrets (--sync-secrets)" >&2
      exit 1
    fi
  fi
}

run_checks() {
  echo "=== Step 1: checks ==="
  require_cmd npm
  require_cmd python3
  require_cmd pip

  (cd "$REPO_ROOT/services/ui/code" && npm ci && npm run lint && npm run build)
  (cd "$REPO_ROOT/services/website/code" && npm ci && npm run build)
  (cd "$REPO_ROOT/services/backoffice/code" && npm ci && npm run lint && npm run build)

  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
    echo "API tests are expected to run in GitHub Actions; skipping local pytest in CI deploy script."
  else
    if command -v pytest >/dev/null 2>&1; then
      (
        export LLM_BACKEND=local_deterministic AUTH_MODE=dev_bypass APP_ENV=local
        cd "$REPO_ROOT/services/api/code" && pytest
      )
    else
      echo "pytest not installed; skipping API tests (install services/api requirements to run)"
    fi
  fi

  setup_cdk_venv
  (cd "$CDK_DIR" && AIORG_CDK_SKIP_BUNDLING_DEPS=1 npx --yes aws-cdk@2 synth --no-lookups >/dev/null)
  echo "Checks passed."
}

setup_cdk_venv() {
  if [[ ! -d "$CDK_DIR/.venv" ]]; then
    python3 -m venv "$CDK_DIR/.venv"
  fi
  # shellcheck disable=SC1091
  source "$CDK_DIR/.venv/bin/activate"
  pip install --quiet -r "$CDK_DIR/requirements.txt"
}

run_infra() {
  echo "=== Step 2: infra (CDK) ==="
  setup_cdk_venv
  cd "$CDK_DIR"
  export AWS_REGION AWS_ACCOUNT_ID CDK_STACK_NAME
  if [[ "$DRY_RUN" -eq 1 ]]; then
    run_cdk diff "$CDK_STACK_NAME" || true
    echo "Dry run: skipped cdk deploy"
    return
  fi
  run_cdk deploy "$CDK_STACK_NAME" --require-approval never
}

_migrate_payload_retriable() {
  local body="$1"
  [[ -z "$body" ]] && return 1
  if grep -qiE 'DatabaseResumingException|auto-paused|HttpEndpointNotEnabled|ThrottlingException' <<<"$body"; then
    return 0
  fi
  return 1
}

invoke_migrate_lambda() {
  local outfile invoke_result fn_error body attempt=1 max_attempts=15 delay=3 payload
  outfile="$(mktemp)"
  if [[ "$REESTABLISH_DOGFOOD" -eq 1 ]]; then
    payload="$(jq -n \
      --arg org_id "${DOGFOOD_AUTH0_ORG_ID:-}" \
      --arg admin_email "${DOGFOOD_ADMIN_EMAIL:-${BACKOFFICE_STAFF_ALLOWLIST%%,*}}" \
      --arg admin_user_id "${DOGFOOD_ADMIN_USER_ID:-}" \
      '{reestablish_dogfood: true, dogfood_auth0_org_id: (if $org_id != "" then $org_id else null end), dogfood_admin_email: (if $admin_email != "" then $admin_email else null end), dogfood_admin_user_id: (if $admin_user_id != "" then $admin_user_id else null end)}')"
  else
    payload='{}'
  fi
  while [[ "$attempt" -le "$max_attempts" ]]; do
    if ! invoke_result="$(aws lambda invoke \
      --region "$AWS_REGION" \
      --cli-read-timeout 310 \
      --function-name "aiorg-migrate-lambda:live" \
      --payload "$payload" \
      --cli-binary-format raw-in-base64-out \
      "$outfile" \
      --output json 2>&1)"; then
      echo "migrate lambda invoke failed (attempt $attempt)" >&2
      echo "$invoke_result" >&2
      cat "$outfile" >&2 || true
      rm -f "$outfile"
      exit 1
    fi
    fn_error="$(jq -r '.FunctionError // empty' <<<"$invoke_result")"
    body="$(cat "$outfile" 2>/dev/null || true)"
    if [[ -z "$fn_error" ]] && ! jq -e '.ok == false or (.error != null and .error != "")' "$outfile" >/dev/null 2>&1; then
      if [[ "$REESTABLISH_DOGFOOD" -eq 1 ]]; then
        jq '.dogfood' "$outfile"
      fi
      rm -f "$outfile"
      echo "migrate lambda ok"
      return 0
    fi
    if _migrate_payload_retriable "$body" && [[ "$attempt" -lt "$max_attempts" ]]; then
      echo "migrate lambda transient error (attempt $attempt/$max_attempts); retry in ${delay}s" >&2
      sleep "$delay"
      delay=$(( delay < 30 ? delay * 2 : 30 ))
      attempt=$(( attempt + 1 ))
      continue
    fi
    echo "migrate lambda FunctionError=${fn_error:-payload}" >&2
    cat "$outfile" >&2 || true
    rm -f "$outfile"
    exit 1
  done
  rm -f "$outfile"
  echo "migrate lambda exhausted retries" >&2
  exit 1
}

publish_lambda_version() {
  local fn="$1"
  aws lambda publish-version \
    --region "$AWS_REGION" \
    --function-name "$fn" \
    --query Version \
    --output text
}

get_alias_version() {
  local fn="$1"
  local alias="$2"
  aws lambda get-alias \
    --region "$AWS_REGION" \
    --function-name "$fn" \
    --name "$alias" \
    --query FunctionVersion \
    --output text 2>/dev/null || echo ""
}

update_alias_atomic() {
  local fn="$1"
  local alias="$2"
  local version="$3"
  aws lambda update-alias \
    --region "$AWS_REGION" \
    --function-name "$fn" \
    --name "$alias" \
    --function-version "$version" \
    >/dev/null
}

codedeploy_appspec() {
  local fn_name="$1"
  local alias_name="$2"
  local current_version="$3"
  local target_version="$4"
  python3 -c '
import json
import sys

fn_name, alias_name, current_version, target_version = sys.argv[1:5]
print(
    json.dumps(
        {
            "version": 0.0,
            "Resources": [
                {
                    fn_name: {
                        "Type": "AWS::Lambda::Function",
                        "Properties": {
                            "Name": fn_name,
                            "Alias": alias_name,
                            "CurrentVersion": str(current_version),
                            "TargetVersion": str(target_version),
                        },
                    }
                }
            ],
        }
    )
)
' "$fn_name" "$alias_name" "$current_version" "$target_version"
}

find_codedeploy_group() {
  local fn="$1"
  local -a candidates=(
    "aiorg-prod-lambdas"
    "$fn"
    "${fn}-live"
    "${fn}:live"
    "aiorg-${fn}"
  )
  local app dg
  for app in "${candidates[@]}"; do
    local groups_json
    groups_json="$(aws deploy list-deployment-groups \
      --region "$AWS_REGION" \
      --application-name "$app" \
      --output json 2>/dev/null || true)"
    if [[ -n "$groups_json" ]]; then
      dg="$(jq -r --arg target "${fn}-live" '
        (.deploymentGroups // [])
        | (map(select(. == $target))[0] // .[0] // empty)
      ' <<<"$groups_json")"
      if [[ -n "$dg" ]]; then
        echo "$app"$'\t'"$dg"
        return 0
      fi
    fi
  done
  return 1
}

shift_alias_codedeploy() {
  local fn="$1"
  local alias="$2"
  local target_version="$3"
  local mapping app dg appspec deployment_id prev
  if ! mapping="$(find_codedeploy_group "$fn" "$alias")"; then
    echo "CodeDeploy deployment group not found for $fn (use --initial for first bring-up)" >&2
    exit 1
  fi
  app="${mapping%%$'\t'*}"
  dg="${mapping#*$'\t'}"
  prev="$(get_alias_version "$fn" "$alias")"
  appspec="$(codedeploy_appspec "$fn" "$alias" "$prev" "$target_version")"
  local revision_file
  revision_file="$(mktemp)"
  jq -n --arg content "$appspec" \
    '{revisionType:"AppSpecContent",appSpecContent:{content:$content}}' >"$revision_file"
  deployment_id="$(aws deploy create-deployment \
    --region "$AWS_REGION" \
    --application-name "$app" \
    --deployment-group-name "$dg" \
    --revision "file://$revision_file" \
    --deployment-config-name "$CODEDEPLOY_LINEAR" \
    --description "AIOrg deploy shift $fn:$alias -> $target_version" \
    --query deploymentId \
    --output text)"
  rm -f "$revision_file"
  echo "CodeDeploy $fn deployment $deployment_id (app=$app group=$dg)"
  if ! aws deploy wait deployment-successful \
    --region "$AWS_REGION" \
    --deployment-id "$deployment_id"; then
    echo "CodeDeploy shift failed for $fn" >&2
    exit 1
  fi
}

shift_alias() {
  local fn="$1"
  local new_version="$2"
  local prev
  prev="$(get_alias_version "$fn" live)"
  if [[ -z "$prev" || "$prev" == "None" ]]; then
    aws lambda create-alias \
      --region "$AWS_REGION" \
      --function-name "$fn" \
      --name live \
      --function-version "$new_version" \
      >/dev/null
    echo "Created :live alias for $fn -> $new_version"
    return
  fi
  if [[ "$prev" == "$new_version" ]]; then
    echo "$fn :live already at $new_version"
    return
  fi
  if [[ "$INITIAL_DEPLOY" -eq 0 ]]; then
    shift_alias_codedeploy "$fn" live "$new_version"
  else
    update_alias_atomic "$fn" live "$new_version"
    echo "Updated $fn:live $prev -> $new_version (atomic)"
  fi
}

atomic_shift_live() {
  local fn="$1"
  local new_version="$2"
  local prev
  prev="$(get_alias_version "$fn" live)"
  if [[ -z "$prev" || "$prev" == "None" ]]; then
    aws lambda create-alias \
      --region "$AWS_REGION" \
      --function-name "$fn" \
      --name live \
      --function-version "$new_version" \
      >/dev/null
    echo "Created :live alias for $fn -> $new_version"
    return
  fi
  if [[ "$prev" == "$new_version" ]]; then
    echo "$fn :live already at $new_version"
    return
  fi
  update_alias_atomic "$fn" live "$new_version"
  echo "Updated $fn:live $prev -> $new_version (atomic)"
}

run_schema() {
  echo "=== Step 3: schema (migrate lambda) ==="
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "Dry run: skipped migrate invoke"
    return
  fi
  require_cmd aws
  require_cmd jq
  local migrate_ver
  migrate_ver="$(publish_lambda_version "aiorg-migrate-lambda")"
  echo "Published aiorg-migrate-lambda version $migrate_ver"
  update_alias_atomic "aiorg-migrate-lambda" live "$migrate_ver"
  invoke_migrate_lambda
}

run_backend_shift() {
  echo "=== Step 4: backend rolling shift ==="
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "Dry run: skipped lambda publish/shift"
    return
  fi
  require_cmd aws
  local api_ver worker_ver
  api_ver="$(publish_lambda_version "aiorg-api-lambda")"
  echo "Published aiorg-api-lambda version $api_ver"
  worker_ver="$(publish_lambda_version "aiorg-worker-lambda")"
  echo "Published aiorg-worker-lambda version $worker_ver"

  local api_pid worker_pid shift_rc=0
  shift_alias "aiorg-api-lambda" "$api_ver" &
  api_pid=$!
  shift_alias "aiorg-worker-lambda" "$worker_ver" &
  worker_pid=$!
  wait "$api_pid" || shift_rc=$?
  wait "$worker_pid" || shift_rc=$?
  if [[ "$shift_rc" -ne 0 ]]; then
    echo "ERROR: CodeDeploy alias shift failed" >&2
    exit "$shift_rc"
  fi

  local disp_ver form_ver
  disp_ver="$(publish_lambda_version "aiorg-dispatcher-lambda")"
  echo "Published aiorg-dispatcher-lambda version $disp_ver"
  atomic_shift_live "aiorg-dispatcher-lambda" "$disp_ver"

  form_ver="$(publish_lambda_version "aiorg-website-form-lambda")"
  echo "Published aiorg-website-form-lambda version $form_ver"
  atomic_shift_live "aiorg-website-form-lambda" "$form_ver"

  if ! step_enabled schema; then
    local migrate_ver
    migrate_ver="$(publish_lambda_version "aiorg-migrate-lambda")"
    echo "Published aiorg-migrate-lambda version $migrate_ver"
    atomic_shift_live "aiorg-migrate-lambda" "$migrate_ver"
  fi
}

cloudfront_dist_for_alias() {
  local alias="$1"
  if [[ -z "$CF_DISTRIBUTIONS_JSON" ]]; then
    CF_DISTRIBUTIONS_JSON="$(aws cloudfront list-distributions --output json)"
  fi
  jq -r --arg a "$alias" '
    .DistributionList.Items[]?
    | select(.Aliases.Items[]? == $a)
    | .Id' <<<"$CF_DISTRIBUTIONS_JSON" | head -n 1
}

publish_spa() {
  local service_dir="$1"
  local bucket="$2"
  local cf_alias="$3"

  echo "Publishing SPA $cf_alias -> s3://$bucket"
  if [[ "${SKIP_SPA_BUILD:-0}" == "1" && -f "$service_dir/dist/index.html" ]]; then
    echo "Using prebuilt SPA assets in $service_dir/dist"
  else
    (
      cd "$service_dir"
      export VITE_API_BASE_URL="${VITE_API_BASE_URL:-https://api.aiorg.ceptionlabs.ai}"
      npm ci
      npm run build
    )
  fi

  local dist="$service_dir/dist"
  if [[ ! -d "$dist" ]]; then
    echo "Missing build output: $dist" >&2
    exit 1
  fi

  if [[ -d "$dist/assets" ]]; then
    aws s3 sync "$dist/assets" "s3://${bucket}/assets" \
      --region "$AWS_REGION" \
      --cache-control "public, max-age=31536000, immutable"
  fi

  aws s3 sync "$dist" "s3://${bucket}" \
    --region "$AWS_REGION" \
    --exclude "assets/*" \
    --cache-control "public, max-age=0, must-revalidate"

  local dist_id
  dist_id="$(cloudfront_dist_for_alias "$cf_alias")"
  if [[ -z "$dist_id" ]]; then
    echo "CloudFront distribution not found for alias $cf_alias" >&2
    exit 1
  fi
  aws cloudfront create-invalidation \
    --distribution-id "$dist_id" \
    --paths "/index.html" "/" \
    >/dev/null
  echo "Invalidated CloudFront $dist_id for $cf_alias"
}

run_frontends() {
  echo "=== Step 5: frontends ==="
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "Dry run: skipped SPA publish"
    return
  fi
  require_cmd aws
  require_cmd jq
  publish_spa "$REPO_ROOT/services/ui/code" \
    "aiorg-ui-prod-${AWS_ACCOUNT_ID}" \
    "app.aiorg.ceptionlabs.ai"
  publish_spa "$REPO_ROOT/services/backoffice/code" \
    "aiorg-backoffice-prod-${AWS_ACCOUNT_ID}" \
    "backoffice.aiorg.ceptionlabs.ai"
  publish_spa "$REPO_ROOT/services/website/code" \
    "aiorg-website-prod-${AWS_ACCOUNT_ID}" \
    "aiorg.ceptionlabs.ai"
}

run_verify() {
  echo "=== Step 6: verify ==="
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "Dry run: skipped verify.sh"
    return
  fi
  bash "$VERIFY_SH"
}

main() {
  load_environment

  if step_enabled verify && [[ "$VERIFY_ONLY" -eq 1 ]]; then
    run_verify
    exit 0
  fi

  if step_enabled checks && [[ "$SKIP_CHECKS" -eq 0 ]]; then
    run_checks
  elif step_enabled checks; then
    echo "Skipping checks (--skip-checks)"
  fi

  if step_enabled infra; then run_infra; fi
  if step_enabled schema; then run_schema; fi
  if step_enabled backend; then run_backend_shift; fi
  if step_enabled frontends; then run_frontends; fi
  if step_enabled verify; then run_verify; fi

  echo "Deploy sequence complete."
}

main "$@"