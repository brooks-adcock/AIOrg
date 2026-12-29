#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG_DIR="$SCRIPT_DIR/logs"
LOG_FILE="$LOG_DIR/docker.log"
COMPOSE_FILE="$SCRIPT_DIR/services/docker-compose.dev.yml"
COMPOSE_PROJECT="$("$SCRIPT_DIR/devops/compose_project_name.sh" "$SCRIPT_DIR")"
SHARED_START="${HOME}/Projects/Shared/dev_start_default.sh"
SHARED_STOP="${HOME}/Projects/Shared/dev_stop_default.sh"

mkdir -p "$LOG_DIR"

# shellcheck source=devops/ensure_docker.sh
source "$SCRIPT_DIR/devops/ensure_docker.sh"
ensureDocker

echo "" >> "$LOG_FILE"
echo "================================================================================" >> "$LOG_FILE"
echo "=== START: $(date)" >> "$LOG_FILE"
echo "================================================================================" >> "$LOG_FILE"

is_force=0
for arg in "$@"; do
    case "${arg}" in
        --force|-force) is_force=1 ;;
    esac
done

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

published_ports="$(docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" config | awk '/published:/ { gsub(/["'\'']/, "", $2); if ($2 != "") print $2 }' | paste -sd, -)"

if [[ -x "$SHARED_START" && -n "$published_ports" ]]; then
    shared_args=(--root "$SCRIPT_DIR" --ports "$published_ports")
    if [[ "$is_force" -eq 1 ]]; then
        shared_args+=(--force)
    fi
    shared_args+=(-- docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" up -d)
    "$SHARED_START" "${shared_args[@]}"
else
    docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" up -d
fi

echo "✅ Services started in background"
echo "📄 Logs: $LOG_FILE"
echo "   ./dev_tail.sh"

(
    for _ in {1..30}; do
        if docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" exec -T -w /app/code api python -m aiorg.seed >> "$LOG_FILE" 2>&1; then
            break
        fi
        sleep 1
    done
) &

docker compose -p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE" logs -f >> "$LOG_FILE" 2>&1 &
