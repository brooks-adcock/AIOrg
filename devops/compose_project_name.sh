#!/bin/bash
# Compose project name for a repo root. Image tags are <project>-<service>, so
# this must not be the directory that holds the compose file — every checkout
# that keeps its file in services/ would otherwise share services-api.
#
# Prefer the GitHub repository name on origin. Fall back to the root directory
# name. Compose only allows ^[a-z0-9][a-z0-9_-]*$.
set -euo pipefail

root="${1:-}"
if [[ -z "${root}" ]]; then
  echo "usage: $0 REPO_ROOT" >&2
  exit 2
fi

raw=""
if remote="$(git -C "${root}" remote get-url origin 2>/dev/null)"; then
  remote="${remote%.git}"
  remote="${remote%/}"
  raw="${remote##*/}"
fi
if [[ -z "${raw}" ]]; then
  raw="$(basename "${root}")"
fi

name="$(printf '%s' "${raw}" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C tr -c 'a-z0-9_-' '-')"
name="${name#-}"
name="${name%-}"
while [[ "${name}" == *--* ]]; do
  name="${name//--/-}"
done

if [[ ! "${name}" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
  echo "Cannot derive a Compose project name from '${raw}'." >&2
  exit 1
fi
printf '%s\n' "${name}"
