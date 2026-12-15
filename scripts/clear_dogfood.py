#!/usr/bin/env python3
"""Clear dogfood test context content, collection children, runs, and archived test nodes.

Preserves:
- All non-archived guidance contexts and their versions/content
- All agents, agent_versions (prompts, models, configs, wiring, is_enabled)
- All non-archived top-level document and collection context nodes (positions, routes, RBAC, is_enabled)

Clears:
- All collection child items (calls, call notes, PRDs, stories, bugs, issues, CRM accounts/opps/contacts, etc.)
- All version history/content on non-guidance document contexts (resets current_version_id to NULL)
- All archived test/E2E contexts
- All agent_runs, usage_events, and agent_sessions

Usage:
    ./scripts/clear_dogfood.py            # clear dogfood test data
    ./scripts/clear_dogfood.py --dry-run  # preview counts without modifying Postgres
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_CONTAINER = "aiorg-api-1"
TENANT_SLUG = "dogfood"


def _run_in_container(argv: list[str], container: str) -> int:
    if not shutil.which("docker"):
        print("Error: aiorg is not importable locally and `docker` is not on PATH.", file=sys.stderr)
        return 1
    script_text = Path(__file__).read_text(encoding="utf-8")
    cmd = [
        "docker",
        "exec",
        "-i",
        "-e",
        "PYTHONPATH=/app/code",
        container,
        "python",
        "-",
        *argv,
    ]
    proc = subprocess.run(cmd, input=script_text, text=True)
    return proc.returncode


def clear_dogfood(*, dry_run: bool = False) -> None:
    from aiorg import db

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute("select id from tenants where slug = %s", (TENANT_SLUG,))
            tenant = cur.fetchone()
            if not tenant:
                print(f"Tenant '{TENANT_SLUG}' not found; nothing to clear.")
                return
            tenant_id = tenant["id"]

            cur.execute(
                """
                select id, node_kind, path, parent_context_id, is_archived
                from contexts
                where tenant_id = %s
                """,
                (tenant_id,),
            )
            all_contexts = cur.fetchall()

            delete_ctx_ids = [
                row["id"]
                for row in all_contexts
                if row["parent_context_id"] is not None or row["is_archived"]
            ]
            child_count = sum(
                1 for row in all_contexts if row["parent_context_id"] is not None
            )
            archived_top_count = sum(
                1
                for row in all_contexts
                if row["parent_context_id"] is None and row["is_archived"]
            )
            doc_ctx_ids = [
                row["id"]
                for row in all_contexts
                if row["node_kind"] == "document"
                and row["parent_context_id"] is None
                and not row["is_archived"]
            ]
            guidance_count = sum(
                1
                for row in all_contexts
                if row["node_kind"] == "guidance"
                and row["parent_context_id"] is None
                and not row["is_archived"]
            )
            collection_count = sum(
                1
                for row in all_contexts
                if row["node_kind"] == "collection"
                and row["parent_context_id"] is None
                and not row["is_archived"]
            )

            clear_version_ctx_ids = list(dict.fromkeys(delete_ctx_ids + doc_ctx_ids))

            if clear_version_ctx_ids:
                cur.execute(
                    """
                    select id from context_versions
                    where tenant_id = %s and context_id = any(%s)
                    """,
                    (tenant_id, clear_version_ctx_ids),
                )
                target_version_ids = [row["id"] for row in cur.fetchall()]
            else:
                target_version_ids = []

            cur.execute(
                "select count(*)::int as n from agent_runs where tenant_id = %s",
                (tenant_id,),
            )
            runs_count = cur.fetchone()["n"]
            cur.execute(
                "select count(*)::int as n from usage_events where tenant_id = %s",
                (tenant_id,),
            )
            usage_count = cur.fetchone()["n"]
            cur.execute(
                "select count(*)::int as n from agent_sessions where tenant_id = %s",
                (tenant_id,),
            )
            sessions_count = cur.fetchone()["n"]
            cur.execute(
                "select count(*)::int as n from agents where tenant_id = %s",
                (tenant_id,),
            )
            agents_count = cur.fetchone()["n"]

            if dry_run:
                print(
                    f"[dry-run] Would clear for '{TENANT_SLUG}': "
                    f"{child_count} collection children, "
                    f"{archived_top_count} archived top-level contexts, "
                    f"{len(target_version_ids)} context versions (across {len(doc_ctx_ids)} documents + deleted items), "
                    f"{runs_count} agent_runs, {usage_count} usage_events, {sessions_count} agent_sessions."
                )
                print(
                    f"[dry-run] Would preserve: "
                    f"{guidance_count} guidance contexts (with content), "
                    f"{len(doc_ctx_ids)} document nodes, {collection_count} collection nodes, "
                    f"{agents_count} agents (with prompts, wiring, and on/off state)."
                )
                return

            cur.execute(
                """
                update context_versions
                set run_id = null
                where tenant_id = %s and run_id is not null
                """,
                (tenant_id,),
            )
            cur.execute(
                """
                update agent_runs
                set blocked_by_run_id = null
                where tenant_id = %s and blocked_by_run_id is not null
                """,
                (tenant_id,),
            )
            cur.execute("delete from agent_runs where tenant_id = %s", (tenant_id,))
            cur.execute("delete from usage_events where tenant_id = %s", (tenant_id,))
            cur.execute("delete from agent_sessions where tenant_id = %s", (tenant_id,))

            if clear_version_ctx_ids:
                cur.execute(
                    """
                    update contexts
                    set current_version_id = null, updated_at = now()
                    where tenant_id = %s and id = any(%s)
                    """,
                    (tenant_id, clear_version_ctx_ids),
                )

            if target_version_ids:
                cur.execute(
                    """
                    delete from version_citations
                    where tenant_id = %s
                      and (
                        source_version_id = any(%s)
                        or context_version_id = any(%s)
                      )
                    """,
                    (tenant_id, target_version_ids, target_version_ids),
                )
                cur.execute(
                    """
                    delete from version_sources
                    where tenant_id = %s
                      and (
                        source_version_id = any(%s)
                        or context_version_id = any(%s)
                      )
                    """,
                    (tenant_id, target_version_ids, target_version_ids),
                )
                cur.execute(
                    """
                    update context_versions
                    set parent_version_id = null, reverted_to_version_id = null
                    where tenant_id = %s and id = any(%s)
                    """,
                    (tenant_id, target_version_ids),
                )
                cur.execute(
                    """
                    delete from context_versions
                    where tenant_id = %s and id = any(%s)
                    """,
                    (tenant_id, target_version_ids),
                )

            if doc_ctx_ids:
                cur.execute(
                    """
                    delete from context_entity_links
                    where tenant_id = %s and source_context_id = any(%s)
                    """,
                    (tenant_id, doc_ctx_ids),
                )

            if delete_ctx_ids:
                cur.execute(
                    """
                    delete from agent_version_sources
                    where tenant_id = %s and source_context_id = any(%s)
                    """,
                    (tenant_id, delete_ctx_ids),
                )
                cur.execute(
                    """
                    delete from agent_version_outputs
                    where tenant_id = %s and target_context_id = any(%s)
                    """,
                    (tenant_id, delete_ctx_ids),
                )
                cur.execute(
                    """
                    delete from graph_edge_routes
                    where tenant_id = %s
                      and (source_node_id = any(%s) or target_node_id = any(%s))
                    """,
                    (tenant_id, delete_ctx_ids, delete_ctx_ids),
                )
                cur.execute(
                    """
                    delete from graph_node_positions
                    where tenant_id = %s and node_id = any(%s)
                    """,
                    (tenant_id, delete_ctx_ids),
                )
                cur.execute(
                    """
                    delete from contexts
                    where tenant_id = %s and id = any(%s)
                    """,
                    (tenant_id, delete_ctx_ids),
                )

    print(
        f"Cleared '{TENANT_SLUG}': "
        f"{child_count} collection children, "
        f"{archived_top_count} archived test contexts, "
        f"{len(target_version_ids)} context versions (across {len(doc_ctx_ids)} documents + deleted items), "
        f"{runs_count} agent_runs, {usage_count} usage_events, {sessions_count} agent_sessions."
    )
    print(
        f"Preserved: "
        f"{guidance_count} guidance contexts (with content), "
        f"{len(doc_ctx_ids)} document nodes, {collection_count} collection nodes, "
        f"{agents_count} agents (with prompts, wiring, and on/off state)."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clear dogfood test context/collection content while preserving guidance, prompts, and wiring."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be cleared without modifying the database.",
    )
    parser.add_argument(
        "--container",
        default=DEFAULT_CONTAINER,
        help=f"Docker container to execute inside when run from host (default: {DEFAULT_CONTAINER}).",
    )
    args = parser.parse_args(argv)

    try:
        import aiorg  # noqa: F401
    except ImportError:
        forward = ["--dry-run"] if args.dry_run else []
        return _run_in_container(forward, args.container)

    clear_dogfood(dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
