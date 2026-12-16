#!/usr/bin/env python3
"""Set is_enabled on all dogfood graph nodes (agents and top-level contexts).

Edit the NODES dict below to choose which agents and contexts are turned on.
Agent keys are agent slugs (no '/'); context keys are context paths (contain '/').

Usage:
    ./scripts/turn_on_some.py            # apply NODES to the dogfood tenant
    ./scripts/turn_on_some.py --dry-run  # preview changes without modifying Postgres
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_CONTAINER = "aiorg-api-1"
TENANT_SLUG = "dogfood"

# Complete dogfood node toggle map (69 top-level nodes: 40 agents + 29 contexts).
# Flip entries between True and False to control which subgraph is active.
NODES: dict[str, bool] = {
    # --- Agents (by slug) ---
    # Wave 1: Ears
    "account-ear": True,
    "cx-ear": True,
    "product-ear": True,
    # Sales
    "account-manager": False,
    "account-updater": False,
    "ae-enablement": False,
    "gong-pull": False,
    "handoff-writer": False,
    "inbound-sdr": False,
    "opportunity-updater": False,
    "salesforce": False,
    "salesforce-account-push": False,
    "salesforce-opportunity-push": False,
    "salesforce-pull": False,
    "sdr-enablement": False,
    # Marketing
    "battlecard-writer": False,
    "competitive-researcher": False,
    "objection-analyst": False,
    # Product
    "documentarian": False,
    "notion": False,
    "notion-push": False,
    "product-manager": False,
    "product-researcher": False,
    # Engineering
    "bug-triage": False,
    "cursor": False,
    "engineering-manager": False,
    "engineering-planning": False,
    "github": False,
    "jira": False,
    "jira-push": False,
    "release-notes": False,
    # CX
    "cx-evangelist": False,
    "escalation-router": False,
    "in-app-ai-support": False,
    "support-agent": False,
    "zendesk": False,
    "zendesk-pull": False,
    "zendesk-push": False,
    # Operations
    "agent-supervisor": False,
    "zoom-pull": False,
    # --- Contexts: Collections (by path) ---
    # Conversations input + Ear destination collections
    "raw/prospect-calls": True,
    "cx/call-notes": True,
    "product/call-notes": True,
    "sales/call-notes": True,
    # Other collections
    "crm/accounts": False,
    "crm/contacts": False,
    "crm/opportunities": False,
    "cx/escalations": False,
    "engineering/bugs": False,
    "engineering/release-notes": False,
    "engineering/stories": False,
    "product/prds": False,
    "raw/customer-issues": False,
    "raw/meeting-transcripts": False,
    "sales/account-actions": False,
    "sales/closed-won-handoffs": False,
    # --- Contexts: Documents (by path) ---
    "marketing/battlecards": False,
    "marketing/objection-handling": False,
    "product/documentation": False,
    "research/competitive-intelligence": False,
    "research/cx-pains": False,
    "research/product-gaps": False,
    "sales/ae-enablement": False,
    "sales/sdr-enablement": False,
    # --- Contexts: Guidance (by path) ---
    "engineering/architecture-standards": False,
    "product/positioning-tone": False,
    "product/strategy": False,
    "sales/account-manager-guidance": False,
    "sales/pricing-packaging": False,
}


def _run_in_container(argv: list[str], container: str) -> int:
    if not shutil.which("docker"):
        print(
            "Error: aiorg is not importable locally and `docker` is not on PATH.",
            file=sys.stderr,
        )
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


def apply_node_states(*, dry_run: bool = False) -> int:
    from aiorg import db

    agent_targets = {k: v for k, v in NODES.items() if "/" not in k}
    context_targets = {k: v for k, v in NODES.items() if "/" in k}

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute("select id from tenants where slug = %s", (TENANT_SLUG,))
            tenant = cur.fetchone()
            if not tenant:
                print(f"Tenant '{TENANT_SLUG}' not found.", file=sys.stderr)
                return 1
            tenant_id = tenant["id"]

            cur.execute(
                "select id, slug, is_enabled from agents where tenant_id = %s",
                (tenant_id,),
            )
            db_agents = {row["slug"]: row for row in cur.fetchall()}

            cur.execute(
                """
                select id, path, is_enabled
                from contexts
                where tenant_id = %s
                  and parent_context_id is null
                  and not is_archived
                """,
                (tenant_id,),
            )
            db_contexts = {row["path"]: row for row in cur.fetchall()}

            unknown_agents = sorted(set(agent_targets) - set(db_agents))
            unknown_contexts = sorted(set(context_targets) - set(db_contexts))
            unlisted_agents = sorted(set(db_agents) - set(agent_targets))
            unlisted_contexts = sorted(set(db_contexts) - set(context_targets))

            if unknown_agents:
                print(f"Warning: unknown agent slugs in NODES: {unknown_agents}", file=sys.stderr)
            if unknown_contexts:
                print(f"Warning: unknown context paths in NODES: {unknown_contexts}", file=sys.stderr)
            if unlisted_agents:
                print(f"Warning: DB agents missing from NODES (unchanged): {unlisted_agents}", file=sys.stderr)
            if unlisted_contexts:
                print(f"Warning: DB contexts missing from NODES (unchanged): {unlisted_contexts}", file=sys.stderr)

            agent_changes: list[tuple[str, bool, bool]] = []
            for slug, desired in sorted(agent_targets.items()):
                row = db_agents.get(slug)
                if not row:
                    continue
                current = bool(row["is_enabled"])
                if current != desired:
                    agent_changes.append((slug, current, desired))
                    if not dry_run:
                        cur.execute(
                            """
                            update agents
                            set is_enabled = %s, updated_at = now()
                            where tenant_id = %s and id = %s
                            """,
                            (desired, tenant_id, row["id"]),
                        )
                if not desired and not dry_run:
                    cur.execute(
                        """
                        update agent_runs
                        set status = 'skipped_noop',
                            error_message = 'Stopped (node disabled)',
                            finished_at = now()
                        where tenant_id = %s
                          and agent_id = %s
                          and status in ('pending', 'running')
                        """,
                        (tenant_id, row["id"]),
                    )

            context_changes: list[tuple[str, bool, bool]] = []
            for path, desired in sorted(context_targets.items()):
                row = db_contexts.get(path)
                if not row:
                    continue
                current = bool(row["is_enabled"])
                if current != desired:
                    context_changes.append((path, current, desired))
                    if not dry_run:
                        cur.execute(
                            """
                            update contexts
                            set is_enabled = %s, updated_at = now()
                            where tenant_id = %s and id = %s
                            """,
                            (desired, tenant_id, row["id"]),
                        )

    prefix = "[dry-run] " if dry_run else ""
    enabled_agents = sorted(k for k, v in agent_targets.items() if v and k in db_agents)
    enabled_contexts = sorted(k for k, v in context_targets.items() if v and k in db_contexts)
    print(
        f"{prefix}Enabled agents ({len(enabled_agents)}/{len(db_agents)}): "
        f"{', '.join(enabled_agents) or '(none)'}"
    )
    print(
        f"{prefix}Enabled contexts ({len(enabled_contexts)}/{len(db_contexts)}): "
        f"{', '.join(enabled_contexts) or '(none)'}"
    )
    if agent_changes or context_changes:
        print(f"{prefix}Changes ({len(agent_changes)} agents, {len(context_changes)} contexts):")
        for slug, old, new in agent_changes:
            print(f"  agent   {slug}: {old} -> {new}")
        for path, old, new in context_changes:
            print(f"  context {path}: {old} -> {new}")
    else:
        print(f"{prefix}No changes needed; DB already matches NODES.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply the NODES boolean map to dogfood agents and top-level contexts."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying the database.",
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

    return apply_node_states(dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
