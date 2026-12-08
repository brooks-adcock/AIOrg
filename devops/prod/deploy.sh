#!/bin/bash
set -euo pipefail

PROD_DIR="$(cd "$(dirname "$0")" && pwd)"
DEVOPS_DIR="$(cd "$PROD_DIR/.." && pwd)"
CDK_DIR="$PROD_DIR/cdk"

if ! resolved_exports="$("$DEVOPS_DIR/resolve_secrets.sh" prod)"; then
  echo "Failed to resolve prod environment" >&2
  exit 1
fi
eval "$resolved_exports"
unset resolved_exports

if ! command -v cdk >/dev/null 2>&1; then
  echo "AWS CDK CLI (cdk) is not installed. Install with: npm install -g aws-cdk" >&2
  exit 1
fi

if [[ ! -d "$CDK_DIR/.venv" ]]; then
  python3 -m venv "$CDK_DIR/.venv"
fi

# shellcheck disable=SC1091
source "$CDK_DIR/.venv/bin/activate"
pip install --quiet -r "$CDK_DIR/requirements.txt"

cd "$CDK_DIR"
cdk deploy --require-approval broadening "$@"
