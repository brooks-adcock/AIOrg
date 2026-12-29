"""AWS Lambda runtime: SQS envelopes, dispatch, worker, and migrations."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from aiorg import db, executor
from aiorg.backoffice import purge_tenant
from aiorg.backoffice_auth import BackofficeStaffContext

SUPPORTED_SCHEMA_VERSIONS: frozenset[int] = frozenset({1})
CURRENT_SCHEMA_VERSION = 1

logger = logging.getLogger(__name__)
_metrics_logger = logging.getLogger("aiorg.metrics")


class UnsupportedEnvelopeVersionError(ValueError):
    pass


def build_queue_envelope(
    *,
    kind: str,
    tenant_id: UUID | str,
    agent_run_id: UUID | str | None = None,
    nodelet_id: str | None = None,
    chat_turn_id: UUID | str | None = None,
    thread_id: UUID | str | None = None,
    schema_version: int = CURRENT_SCHEMA_VERSION,
) -> dict[str, Any]:
    envelope: dict[str, Any] = {
        "schema_version": schema_version,
        "kind": kind,
        "tenant_id": str(tenant_id),
        "agent_run_id": str(agent_run_id) if agent_run_id is not None else None,
        "nodelet_id": nodelet_id,
    }
    if kind == "chat_turn" or chat_turn_id is not None or thread_id is not None:
        if kind == "chat_turn" or chat_turn_id is not None:
            envelope["chat_turn_id"] = (
                str(chat_turn_id) if chat_turn_id is not None else None
            )
        if kind == "chat_turn" or thread_id is not None:
            envelope["thread_id"] = str(thread_id) if thread_id is not None else None
    return envelope


def parse_queue_envelope(raw: str | bytes | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, (str, bytes)):
        payload = json.loads(raw)
    else:
        payload = raw

    schema_version = payload.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise UnsupportedEnvelopeVersionError(
            f"unsupported schema_version: {payload.get('schema_version')}"
        )
    if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise UnsupportedEnvelopeVersionError(
            f"unsupported schema_version: {payload.get('schema_version')}"
        )

    kind = payload.get("kind")
    if kind not in {"agent_run", "tenant_purge", "chat_turn"}:
        raise ValueError(f"unsupported envelope kind: {kind!r}")

    tenant_id = payload.get("tenant_id")
    if not tenant_id or not str(tenant_id).strip():
        raise ValueError("tenant_id is required")

    agent_run_id = payload.get("agent_run_id")
    if kind == "agent_run" and (not agent_run_id or not str(agent_run_id).strip()):
        raise ValueError("agent_run_id is required for agent_run envelopes")

    chat_turn_id = payload.get("chat_turn_id")
    if kind == "chat_turn" and (not chat_turn_id or not str(chat_turn_id).strip()):
        raise ValueError("chat_turn_id is required for chat_turn envelopes")

    thread_id = payload.get("thread_id")

    parsed: dict[str, Any] = {
        "schema_version": schema_version,
        "kind": kind,
        "tenant_id": str(tenant_id),
        "agent_run_id": str(agent_run_id) if agent_run_id is not None else None,
        "nodelet_id": payload.get("nodelet_id"),
    }
    if kind == "chat_turn" or chat_turn_id is not None:
        parsed["chat_turn_id"] = (
            str(chat_turn_id) if chat_turn_id is not None else None
        )
    if kind == "chat_turn" or thread_id is not None:
        parsed["thread_id"] = str(thread_id) if thread_id is not None else None
    return parsed


def emit_worker_emf_metrics(
    *,
    tenant_id: UUID | str,
    status: str,
    nodelet_count: int = 1,
    tokens_used: int = 0,
) -> dict[str, Any]:
    tenant_str = str(tenant_id)
    payload: dict[str, Any] = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": "AIOrg/Worker",
                    "Dimensions": [["TenantId"]],
                    "Metrics": [
                        {"Name": "AgentRunFailed", "Unit": "Count"},
                        {"Name": "AgentRunSkippedNoop", "Unit": "Count"},
                        {"Name": "NodeletCount", "Unit": "Count"},
                        {"Name": "TenantTokensUsed", "Unit": "Count"},
                    ],
                }
            ],
        },
        "TenantId": tenant_str,
        "AgentRunFailed": 1 if status == "failed" else 0,
        "AgentRunSkippedNoop": 1 if status == "skipped_noop" else 0,
        "NodeletCount": nodelet_count,
        "TenantTokensUsed": tokens_used,
    }
    _metrics_logger.info("%s", json.dumps(payload, separators=(",", ":")))
    return payload


def _sqs_client(client: Any | None) -> Any:
    if client is not None:
        return client
    import boto3

    return boto3.client("sqs", region_name=os.environ.get("AWS_REGION", "us-east-1"))


def _enqueue_envelope(
    *,
    envelope: dict[str, Any],
    queue_url: str,
    sqs_client: Any,
) -> None:
    sqs_client.send_message(QueueUrl=queue_url, MessageBody=json.dumps(envelope))


def enqueue_chat_turn(
    *,
    tenant_id: UUID | str,
    thread_id: UUID | str,
    turn_id: UUID | str,
    queue_url: str | None = None,
    sqs_client: Any = None,
) -> bool:
    effective_queue_url = (queue_url or os.environ.get("AGENT_RUNS_QUEUE_URL", "")).strip()
    if not effective_queue_url:
        return False
    envelope = build_queue_envelope(
        kind="chat_turn",
        tenant_id=tenant_id,
        thread_id=thread_id,
        chat_turn_id=turn_id,
    )
    sqs = _sqs_client(sqs_client)
    _enqueue_envelope(
        envelope=envelope,
        queue_url=effective_queue_url,
        sqs_client=sqs,
    )
    return True


def dispatch_due_work(
    *,
    limit: int = 25,
    queue_url: str | None = None,
    sqs_client: Any = None,
) -> dict[str, Any]:
    queue_url = (queue_url or os.environ.get("AGENT_RUNS_QUEUE_URL", "")).strip()
    if not queue_url:
        raise RuntimeError("AGENT_RUNS_QUEUE_URL is not configured")

    sqs = _sqs_client(sqs_client)
    worker_id = os.environ.get("WORKER_ID", "lambda-dispatcher").strip() or "lambda-dispatcher"

    enqueued_runs: list[dict[str, Any]] = []
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select * from claim_ready_agent_runs(%s::int, %s::text)",
                (limit, worker_id),
            )
            claimed = cur.fetchall() or []

    for run in claimed:
        envelope = build_queue_envelope(
            kind="agent_run",
            tenant_id=run["tenant_id"],
            agent_run_id=run["id"],
        )
        _enqueue_envelope(envelope=envelope, queue_url=queue_url, sqs_client=sqs)
        enqueued_runs.append(
            {
                "tenant_id": str(run["tenant_id"]),
                "agent_run_id": str(run["id"]),
            }
        )

    enqueued_tenant_purges: list[dict[str, Any]] = []
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id
                from tenants
                where status = 'flagged_for_deletion'
                  and purge_scheduled_at is not null
                  and purge_scheduled_at <= now()
                order by purge_scheduled_at asc
                limit %s
                """,
                (limit,),
            )
            purge_rows = cur.fetchall() or []

    for row in purge_rows:
        envelope = build_queue_envelope(kind="tenant_purge", tenant_id=row["id"])
        _enqueue_envelope(envelope=envelope, queue_url=queue_url, sqs_client=sqs)
        enqueued_tenant_purges.append({"tenant_id": str(row["id"])})

    from aiorg.chat import store as chat_store

    failed_stale_chat_turns = chat_store.fail_stale_turns_batch()
    enqueued_chat_turns: list[dict[str, Any]] = []
    orphaned_turns = chat_store.list_orphaned_queued_turns_batch(limit=limit)
    for row in orphaned_turns:
        envelope = build_queue_envelope(
            kind="chat_turn",
            tenant_id=row["tenant_id"],
            thread_id=row["thread_id"],
            chat_turn_id=row["turn_id"],
        )
        _enqueue_envelope(envelope=envelope, queue_url=queue_url, sqs_client=sqs)
        enqueued_chat_turns.append(
            {
                "tenant_id": str(row["tenant_id"]),
                "thread_id": str(row["thread_id"]),
                "chat_turn_id": str(row["turn_id"]),
            }
        )

    return {
        "enqueued_runs": enqueued_runs,
        "enqueued_tenant_purges": enqueued_tenant_purges,
        "enqueued_chat_turns": enqueued_chat_turns,
        "failed_stale_chat_turns": failed_stale_chat_turns,
    }


def _strip_sql_comments_and_whitespace(sql: str) -> str:
    """Remove comments and outer whitespace; used to detect empty statements."""
    out: list[str] = []
    i = 0
    n = len(sql)
    in_single = False
    dollar_tag: str | None = None

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if not in_single and dollar_tag is None:
            if ch == "-" and nxt == "-":
                while i < n and sql[i] != "\n":
                    i += 1
                continue
            if ch == "/" and nxt == "*":
                i += 2
                while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                    i += 1
                i = min(i + 2, n)
                continue
            if ch == "$":
                tag, j = _read_dollar_quote_delimiter(sql, i)
                if tag is not None:
                    dollar_tag = tag
                    out.append(tag)
                    i = j
                    continue
        if dollar_tag is not None:
            if sql.startswith(dollar_tag, i):
                out.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
                continue
            out.append(ch)
            i += 1
            continue
        if in_single:
            out.append(ch)
            if ch == "'":
                if nxt == "'":
                    out.append(nxt)
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if ch == "'":
            in_single = True
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _read_dollar_quote_delimiter(sql: str, i: int) -> tuple[str | None, int]:
    if i >= len(sql) or sql[i] != "$":
        return None, i
    j = i + 1
    while j < len(sql) and sql[j] != "$" and (sql[j].isalnum() or sql[j] == "_"):
        j += 1
    if j < len(sql) and sql[j] == "$":
        return sql[i : j + 1], j + 1
    return None, i


def _split_sql_statements(sql: str) -> list[str]:
    """RDS Data API allows one statement per execute_statement call."""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql)
    in_line_comment = False
    in_block_comment = False
    in_single = False
    dollar_tag: str | None = None

    def flush() -> None:
        raw = "".join(buf).strip()
        buf.clear()
        if _strip_sql_comments_and_whitespace(raw):
            statements.append(raw)

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if in_line_comment:
            buf.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue

        if in_block_comment:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if dollar_tag is not None:
            if sql.startswith(dollar_tag, i):
                buf.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
            else:
                buf.append(ch)
                i += 1
            continue

        if in_single:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":
                    buf.append(nxt)
                    i += 2
                    continue
                in_single = False
            i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            buf.append(ch)
            buf.append(nxt)
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            buf.append(ch)
            buf.append(nxt)
            i += 2
            continue
        if ch == "$":
            tag, j = _read_dollar_quote_delimiter(sql, i)
            if tag is not None:
                dollar_tag = tag
                buf.append(tag)
                i = j
                continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            flush()
            i += 1
            continue

        buf.append(ch)
        i += 1

    flush()
    return statements


def _resolve_migrations_dir(migrations_dir: str | Path | None) -> Path:
    if migrations_dir is not None:
        return Path(migrations_dir)
    env_dir = os.environ.get("MIGRATIONS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    bare_lambda = Path(__file__).resolve().parents[1] / "migrations"
    if bare_lambda.is_dir():
        return bare_lambda
    candidate = Path(__file__).resolve().parents[3] / "db" / "migrations"
    return candidate


def run_forward_migrations(*, migrations_dir: str | Path | None = None) -> dict[str, Any]:
    migrations_path = _resolve_migrations_dir(migrations_dir)
    if not migrations_path.is_dir():
        raise RuntimeError(f"migrations directory not found: {migrations_path}")

    applied: list[str] = []
    skipped: list[str] = []

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                create table if not exists schema_migrations (
                  version text primary key,
                  applied_at timestamptz not null default now()
                )
                """
            )
            cur.execute("select version from schema_migrations")
            already = {str(row["version"]) for row in (cur.fetchall() or [])}

        for path in sorted(migrations_path.glob("*.sql")):
            version = path.name
            if version in already:
                skipped.append(version)
                continue
            sql = path.read_text(encoding="utf-8")
            with conn.cursor() as cur:
                for stmt in _split_sql_statements(sql):
                    cur.execute(stmt)
                cur.execute(
                    "insert into schema_migrations (version) values (%s)",
                    (version,),
                )
            applied.append(version)

    return {"applied": applied, "skipped": skipped}


def handle_sqs_message(
    raw_body: str | dict[str, Any],
    *,
    sqs_client: Any = None,
    queue_url: str | None = None,
    provider: Any = None,
) -> dict[str, Any]:
    env = parse_queue_envelope(raw_body)

    if env["kind"] == "tenant_purge":
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select status from tenants where id = %s",
                    (env["tenant_id"],),
                )
                row = cur.fetchone()
            if not row or row.get("status") in {"purged", "active"}:
                return {"status": "noop", "tenant_id": env["tenant_id"]}

            res = purge_tenant(
                conn,
                staff=BackofficeStaffContext(
                    email="system@ceptionlabs.ai",
                    display_name="Scheduled Purge",
                    role="system",
                    ip_address=None,
                    request_id=None,
                ),
                tenant_id=UUID(env["tenant_id"]),
                reason="Scheduled 30-day tenant deletion purge",
            )
        return {"status": "purged", "tenant_id": env["tenant_id"], "result": res}

    if env["kind"] == "chat_turn":
        from aiorg.chat.turn import execute_queued_chat_turn

        return execute_queued_chat_turn(
            UUID(env["tenant_id"]),
            UUID(env["chat_turn_id"]),
            worker_id=os.environ.get("WORKER_ID", "lambda-worker"),
            already_claimed=False,
            provider=provider,
        )

    tenant_id = UUID(env["tenant_id"])
    agent_run_id = UUID(env["agent_run_id"])

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select r.*, t.max_concurrent_runs
                from agent_runs r
                join tenants t on t.id = r.tenant_id
                where r.tenant_id = %s and r.id = %s
                """,
                (tenant_id, agent_run_id),
            )
            run = cur.fetchone()

    if not run:
        return {"status": "missing", "run_id": env["agent_run_id"]}

    effective_queue_url = (queue_url or os.environ.get("AGENT_RUNS_QUEUE_URL", "")).strip()
    nodelet_count = int(run.get("nodelet_count") or 1)
    if (
        env.get("nodelet_id") is None
        and nodelet_count > 1
        and effective_queue_url
    ):
        max_concurrent = int(run.get("max_concurrent_runs") or 5)
        fanout_count = min(nodelet_count, max_concurrent)
        sqs = _sqs_client(sqs_client)
        for i in range(fanout_count):
            child = build_queue_envelope(
                kind="agent_run",
                tenant_id=tenant_id,
                agent_run_id=run["id"],
                nodelet_id=str(i),
            )
            _enqueue_envelope(
                envelope=child,
                queue_url=effective_queue_url,
                sqs_client=sqs,
            )
        return {
            "status": "fanned_out",
            "run_id": str(run["id"]),
            "nodelet_count": fanout_count,
        }

    res = executor.execute_agent_run(run, provider=provider)
    tokens_used = int(run.get("input_tokens") or 0) + int(run.get("output_tokens") or 0)
    emit_worker_emf_metrics(
        tenant_id=tenant_id,
        status=str(res.get("status") or "failed"),
        nodelet_count=int(run.get("nodelet_count") or 1),
        tokens_used=tokens_used,
    )
    return res