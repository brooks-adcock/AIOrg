#!/bin/bash
# Nuclear reset. Tearing down never uses real secrets.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_PROJECT="$("${REPO_ROOT}/devops/compose_project_name.sh" "${REPO_ROOT}")"

# shellcheck source=devops/ensure_docker.sh
source "${REPO_ROOT}/devops/ensure_docker.sh"
useDockerDesktop

echo "Borking dev environment..."
docker compose -p "${COMPOSE_PROJECT}" -f "${REPO_ROOT}/services/docker-compose.dev.yml" down -v --remove-orphans 2>/dev/null || true
prune_status=0
docker system prune -af --volumes || prune_status=$?
if [[ -x "${HOME}/Projects/Shared/dev_stop_default.sh" ]]; then
  "${HOME}/Projects/Shared/dev_stop_default.sh" --root "${REPO_ROOT}"
fi
if [[ "${prune_status}" -ne 0 ]]; then
  exit "${prune_status}"
fi
echo "Clean slate."
