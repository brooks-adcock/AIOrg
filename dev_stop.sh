#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG_DIR="$SCRIPT_DIR/logs"
LOG_FILE="$LOG_DIR/docker.log"
COMPOSE_FILE="$SCRIPT_DIR/services/docker-compose.dev.yml"
COMPOSE_PROJECT="$("$SCRIPT_DIR/devops/compose_project_name.sh" "$SCRIPT_DIR")"
SHARED_STOP="${HOME}/Projects/Shared/dev_stop_default.sh"

# shellcheck source=devops/ensure_docker.sh
source "$SCRIPT_DIR/devops/ensure_docker.sh"
useDockerDesktop

echo "" >> "$LOG_FILE"
echo "================================================================================" >> "$LOG_FILE"
echo "=== STOP: $(date)" >> "$LOG_FILE"
echo "================================================================================" >> "$LOG_FILE"

if ! resolved_exports="$("$SCRIPT_DIR/devops/resolve_secrets.sh" local)"; then
  echo "Failed to resolve local secrets" >&2
  exit 1
fi
eval "$resolved_exports"
unset resolved_exports

docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" down
if [[ -x "$SHARED_STOP" ]]; then
    "$SHARED_STOP" --root "$SCRIPT_DIR"
fi

echo "✅ Services stopped"
