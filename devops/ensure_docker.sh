#!/bin/bash
# Source from the dev scripts. On macOS, talk to Docker Desktop.

useDockerDesktop() {
  if [[ "$(uname -s)" != "Darwin" ]]; then
    return 0
  fi
  unset DOCKER_HOST
  export DOCKER_CONTEXT="desktop-linux"
}

ensureDocker() {
  useDockerDesktop
  if docker info >/dev/null 2>&1; then
    return 0
  fi
  if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "Docker is not running." >&2
    return 1
  fi
  echo "Docker is not running. Starting Docker Desktop..."
  open -a Docker
  local deadline=$((SECONDS + 120))
  until docker info >/dev/null 2>&1; do
    if (( SECONDS >= deadline )); then
      echo "Docker Desktop did not become ready." >&2
      return 1
    fi
    sleep 2
  done
}
