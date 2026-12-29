"""Local SKIP LOCKED worker loop."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import logging
import os
import time
from uuid import UUID

from aiorg import db
from aiorg.chat import store as chat_store
from aiorg.chat.turn import execute_queued_chat_turn
from aiorg.executor import execute_agent_run

log = logging.getLogger("aiorg.worker")


def claim_ready_runs(limit: int = 5) -> list[dict]:
    if limit <= 0:
        return []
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
        log.info(
            "skipped noop run %s (%s)",
            result.get("run_id"),
            result.get("reason") or "no changes",
        )
    elif status == "retrying":
        log.warning(
            "run %s retrying (attempt %s): %s",
            result.get("run_id"),
            result.get("attempt_count"),
            result.get("error"),
        )
    else:
        log.warning("run %s %s: %s", result.get("run_id"), status, result.get("error"))


def handle_chat_turn(item: dict) -> None:
    result = execute_queued_chat_turn(
        UUID(str(item["tenant_id"])),
        UUID(str(item["turn_id"])),
        worker_id=os.environ.get("WORKER_ID", "local-worker"),
        already_claimed=True,
    )
    log.info(
        "chat turn %s finished with status %s",
        item.get("turn_id"),
        result.get("status"),
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    interval = float(os.environ.get("WORKER_POLL_INTERVAL_SECONDS", "2"))
    max_concurrency = max(int(os.environ.get("WORKER_MAX_CONCURRENCY", "5")), 1)
    worker_id = os.environ.get("WORKER_ID", "local-worker")
    log.info(
        "worker polling every %ss (max_concurrency=%s)",
        interval,
        max_concurrency,
    )
    active_futures: set[Future[None]] = set()
    last_stale_sweep = 0.0
    with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
        while True:
            try:
                now = time.monotonic()
                if now - last_stale_sweep >= 30.0:
                    chat_store.fail_stale_turns_batch()
                    last_stale_sweep = now

                done = {f for f in active_futures if f.done()}
                for f in done:
                    active_futures.discard(f)
                    try:
                        f.result()
                    except Exception:
                        log.exception("unhandled worker task error")

                available_slots = max_concurrency - len(active_futures)
                if available_slots > 0:
                    turns = chat_store.claim_ready_chat_turns_batch(
                        limit=available_slots,
                        worker_id=worker_id,
                    )
                    for turn in turns:
                        active_futures.add(pool.submit(handle_chat_turn, turn))
                    remaining = max_concurrency - len(active_futures)
                    if remaining > 0:
                        runs = claim_ready_runs(limit=remaining)
                        for run in runs:
                            active_futures.add(pool.submit(handle_run, run))
            except Exception:
                log.exception("worker loop error")
            time.sleep(interval)


if __name__ == "__main__":
    main()