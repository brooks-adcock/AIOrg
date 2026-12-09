"""Local SKIP LOCKED worker loop."""

from __future__ import annotations

import logging
import os
import time

from aiorg import db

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
    """Specialist interactive agents are webhook-driven; batch LLM executor comes later."""
    with db.connect(tenant_id=run["tenant_id"]) as conn:
        with conn.cursor() as cur:
            if not run.get("has_direct_change"):
                cur.execute(
                    """
                    update agent_runs
                    set status = 'skipped_noop', finished_at = now()
                    where id = %s
                    """,
                    (run["id"],),
                )
                log.info("skipped noop run %s", run["id"])
                return

            cur.execute(
                """
                update agent_runs
                set status = 'failed',
                    error_message = 'LLM executor not implemented yet',
                    finished_at = now()
                where id = %s
                """,
                (run["id"],),
            )
            cur.execute(
                """
                with recursive descendants as (
                  select downstream_agent_id as agent_id
                  from agent_dependencies
                  where tenant_id = %s and upstream_agent_id = %s
                  union
                  select d.downstream_agent_id
                  from descendants ds
                  join agent_dependencies d
                    on d.tenant_id = %s and d.upstream_agent_id = ds.agent_id
                )
                update agent_runs r
                set status = 'blocked_upstream',
                    blocked_by_run_id = %s,
                    finished_at = now()
                where r.tenant_id = %s
                  and r.status = 'pending'
                  and r.agent_id in (select agent_id from descendants)
                """,
                (
                    run["tenant_id"],
                    run["agent_id"],
                    run["tenant_id"],
                    run["id"],
                    run["tenant_id"],
                ),
            )
            log.warning("run %s failed: executor stub; blocked downstream pending runs", run["id"])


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
