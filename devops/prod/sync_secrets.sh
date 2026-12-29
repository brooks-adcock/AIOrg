#!/usr/bin/env bash
# Sync resolved prod platform secrets from Dashlane (.env dl:// refs) into AWS Secrets Manager.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
PREFIX="${AWS_SECRETS_PREFIX:-aiorg/prod}"
REGION="${AWS_REGION:-us-east-1}"

if ! aws sts get-caller-identity --region "$REGION" >/dev/null 2>&1; then
  echo "AWS credentials required (SSO login)." >&2
  exit 1
fi

resolved_exports="$("$REPO_ROOT/devops/resolve_secrets.sh" prod)"
# shellcheck disable=SC1090
eval "$resolved_exports"
export PREFIX REGION

python3 <<'PY'
import json
import os
import subprocess

prefix = os.environ["PREFIX"]
region = os.environ["REGION"]
keys = [
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
    "TAVUS_API_KEY",
    "TAVUS_WEBHOOK_SECRET",
    "STRIPE_SECRET_KEY",
    "STRIPE_PUBLISHABLE_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "AUTH0_MGMT_CLIENT_ID",
    "AUTH0_MGMT_CLIENT_SECRET",
    "FORM_REQUEST_API_KEY",
    "FORM_REQUEST_CONTEXT_ID",
    "CHAT_EVENTS_SIGNING_SECRET",
]
data = {k: os.environ[k] for k in keys if os.environ.get(k)}
if not data:
    raise SystemExit("No resolved platform secrets to sync")

def upsert(name: str, value: str) -> None:
    try:
        subprocess.run(
            [
                "aws",
                "secretsmanager",
                "put-secret-value",
                "--secret-id",
                name,
                "--secret-string",
                value,
                "--region",
                region,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        subprocess.run(
            [
                "aws",
                "secretsmanager",
                "create-secret",
                "--name",
                name,
                "--secret-string",
                value,
                "--tags",
                "Key=Project,Value=aiorg",
                "--region",
                region,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )

for key, value in data.items():
    secret_name = f"{prefix}/{key}"
    upsert(secret_name, value)
    print("Synced %s <redacted len=%s>" % (secret_name, len(value)))

aggregate = json.dumps(data)
upsert("%s/platform" % prefix, aggregate)
print("Synced %s/platform <redacted len=%s>" % (prefix, len(aggregate)))

PY