#!/bin/bash

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
START_TIME=$(date +%s)
LOG_FILE="$SCRIPT_DIR/logs/docker.log"
COMPOSE_FILE="$SCRIPT_DIR/services/docker-compose.dev.yml"
COMPOSE_PROJECT="$("$SCRIPT_DIR/devops/compose_project_name.sh" "$SCRIPT_DIR")"
SHARED_STOP="${HOME}/Projects/Shared/dev_stop_default.sh"

# shellcheck source=devops/ensure_docker.sh
source "$SCRIPT_DIR/devops/ensure_docker.sh"
ensureDocker || exit 1

# Log separator
mkdir -p "$SCRIPT_DIR/logs"
echo "" >> "$LOG_FILE"
echo "================================================================================" >> "$LOG_FILE"
echo "=== BUILD STARTED: $(date)" >> "$LOG_FILE"
echo "================================================================================" >> "$LOG_FILE"

# Get specific service if provided
SERVICE=$1

if ! resolved_exports="$("$SCRIPT_DIR/devops/resolve_secrets.sh" local)"; then
  echo "Failed to resolve local secrets" >&2
  exit 1
fi
eval "$resolved_exports" || exit 1
unset resolved_exports

if [ -n "$SERVICE" ]; then
    echo "🏗️ Rebuilding specific service: $SERVICE"
    echo "=== BUILD SERVICE ($SERVICE): $(date)" >> "$LOG_FILE"
    
    # Stop and remove the service and its anonymous volumes (like node_modules)
    docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" rm -fs "$SERVICE" -v
    
    # Fresh build with no cache
    docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" build "$SERVICE" --no-cache
else
    echo "🏗️ Rebuilding all services"
    echo "=== BUILD ALL: $(date)" >> "$LOG_FILE"
    
    # Remove project's containers, locally-built images, and ALL anonymous volumes
    docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" down --rmi local -v
    if [[ -x "$SHARED_STOP" ]]; then
        "$SHARED_STOP" --root "$SCRIPT_DIR"
    fi
    
    # Fresh build with no cache
    docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" build --no-cache
fi

END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))
echo "✅ Build completed in $((DURATION / 60))m $((DURATION % 60))s"
echo "=== BUILD FINISHED: $(date) (Duration: $((DURATION / 60))m $((DURATION % 60))s) ===" >> "$LOG_FILE"

