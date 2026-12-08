#!/bin/sh
set -e

interval="${WORKER_POLL_INTERVAL_SECONDS:-2}"

echo "Worker stub running (poll interval ${interval}s). No application code is deployed yet."

while true; do
  sleep "${interval}"
done
