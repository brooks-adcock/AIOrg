"""Local SKIP LOCKED worker loop."""

from __future__ import annotations

import logging
import os
import time

from aiorg import db
from aiorg.executor import execute_agent_run

log = logging.getLogger("aiorg.worker")


def claim_ready_runs(limit: int = 5) -> list[dict]:
    worker_id = os.environ.get("WORKER_ID", "local-worker")
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select * from claim_ready_agent_runs(%s, %s)",
                (limit, worker_id),
            )
            return cur.fetchall()


def handle_run(run: dict) -> None:
    result = execute_agent_run(run)
    status = result.get("status")
    if status == "succeeded":
        log.info(
            "run %s succeeded (%s versions)",
            result.get("run_id"),
            len(result.get("committed_version_ids") or []),
        )
    elif status == "skipped_noop":
        log.info("skipped noop run %s", result.get("run_id"))
    elif status == "retrying":
        log.warning(
            "run %s retrying (attempt %s): %s",
            result.get("run_id"),
            result.get("attempt_count"),
            result.get("error"),
        )
    else:
        log.warning("run %s %s: %s", result.get("run_id"), status, result.get("error"))


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    interval = float(os.environ.get("WORKER_POLL_INTERVAL_SECONDS", "2"))
    log.info("worker polling every %ss", interval)
    while True:
        try:
            runs = claim_ready_runs()
            for run in runs:
                handle_run(run)
        except Exception:
            log.exception("worker loop error")
        time.sleep(interval)


if __name__ == "__main__":
    main()
