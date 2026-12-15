#!/usr/bin/env python3
"""Post a Markdown test call fixture into Account & Prospect Conversations.

Reads a Markdown fixture with YAML-style frontmatter from scripts/fixtures/calls/,
resolves the `raw/prospect-calls` context ID via GET /v1/graph, and posts the call
to POST /v1/contexts/{id}/children so enabled downstream agents percolate reactively.

Usage:
    ./scripts/send_test_call.py                                  # send default fixture
    ./scripts/send_test_call.py meridian_eval_debrief            # send by fixture stem
    ./scripts/send_test_call.py path/to/call.md --dry-run        # inspect payload only
    ./scripts/send_test_call.py --unique                         # append timestamp to key
    ./scripts/send_test_call.py --list                           # list available fixtures
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "calls"
DEFAULT_FIXTURE = "meridian_eval_debrief"
DEFAULT_API_URL = "http://localhost:8888"
DEFAULT_TENANT = "dogfood"
CONVERSATIONS_PATH = "raw/prospect-calls"


def _parse_scalar(raw: str) -> Any:
    value = raw.strip()
    if not value:
        return ""
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        return value[1:-1]
    lower = value.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "~"):
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value


def _parse_frontmatter_yaml(block: str) -> dict[str, Any]:
    """Parse simple YAML frontmatter (scalars, nested maps, and lists) with stdlib only."""
    try:
        import yaml  # type: ignore[import-not-found]

        loaded = yaml.safe_load(block)
        if not isinstance(loaded, dict):
            raise ValueError("Frontmatter must be a mapping")
        return loaded
    except ImportError:
        pass

    root: dict[str, Any] = {}
    lines = block.splitlines()
    idx = 0

    def parse_map(base_indent: int) -> dict[str, Any]:
        nonlocal idx
        mapping: dict[str, Any] = {}
        while idx < len(lines):
            raw_line = lines[idx]
            if not raw_line.strip() or raw_line.lstrip().startswith("#"):
                idx += 1
                continue
            indent = len(raw_line) - len(raw_line.lstrip(" "))
            if indent < base_indent:
                break
            if indent > base_indent:
                raise ValueError(f"Unexpected indentation on line: {raw_line!r}")
            stripped = raw_line.strip()
            if stripped.startswith("- "):
                break
            if ":" not in stripped:
                raise ValueError(f"Expected key: value on line: {raw_line!r}")
            key, rest = stripped.split(":", 1)
            key = key.strip()
            rest = rest.strip()
            idx += 1
            if rest:
                mapping[key] = _parse_scalar(rest)
                continue
            # Look ahead to determine nested list vs nested map
            next_idx = idx
            while next_idx < len(lines) and (
                not lines[next_idx].strip() or lines[next_idx].lstrip().startswith("#")
            ):
                next_idx += 1
            if next_idx >= len(lines):
                mapping[key] = None
                continue
            next_line = lines[next_idx]
            next_indent = len(next_line) - len(next_line.lstrip(" "))
            if next_indent <= base_indent:
                mapping[key] = None
            elif next_line.strip().startswith("- "):
                mapping[key] = parse_list(next_indent)
            else:
                mapping[key] = parse_map(next_indent)
        return mapping

    def parse_list(base_indent: int) -> list[Any]:
        nonlocal idx
        items: list[Any] = []
        while idx < len(lines):
            raw_line = lines[idx]
            if not raw_line.strip() or raw_line.lstrip().startswith("#"):
                idx += 1
                continue
            indent = len(raw_line) - len(raw_line.lstrip(" "))
            if indent < base_indent:
                break
            stripped = raw_line.strip()
            if not stripped.startswith("- "):
                break
            items.append(_parse_scalar(stripped[2:]))
            idx += 1
        return items

    root = parse_map(0)
    return root


def load_fixture(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise ValueError(f"Fixture {path} must start with YAML frontmatter ('---').")
    end_marker = text.find("\n---\n", 4)
    if end_marker == -1:
        raise ValueError(f"Fixture {path} is missing closing frontmatter ('---').")
    frontmatter_raw = text[4:end_marker]
    body = text[end_marker + 5 :].strip() + "\n"
    meta = _parse_frontmatter_yaml(frontmatter_raw)

    key = str(meta.get("key") or path.stem).strip()
    title = str(meta.get("title") or key.replace("-", " ").title()).strip()
    change_summary = str(meta.get("change_summary") or f"Test call fixture: {title}").strip()
    properties = meta.get("properties")
    if properties is not None and not isinstance(properties, dict):
        raise ValueError(f"Fixture {path} 'properties' must be a mapping.")

    payload: dict[str, Any] = {
        "key": key,
        "title": title,
        "markdown": body,
        "change_summary": change_summary,
    }
    if properties:
        payload["properties"] = properties
    return payload


def resolve_fixture_path(arg: str | None) -> Path:
    if not arg:
        candidate = FIXTURES_DIR / f"{DEFAULT_FIXTURE}.md"
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"Default fixture not found: {candidate}")

    direct = Path(arg)
    if direct.is_file():
        return direct
    for candidate in (FIXTURES_DIR / arg, FIXTURES_DIR / f"{arg}.md"):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"Fixture {arg!r} not found (checked literal path and {FIXTURES_DIR})."
    )


def _http_json(
    method: str,
    url: str,
    *,
    tenant: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    headers = {
        "X-Tenant-Slug": tenant,
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw)
        except json.JSONDecodeError:
            detail = raw
        return exc.code, detail


def find_conversations_context_id(api_url: str, tenant: str) -> str:
    status, data = _http_json("GET", f"{api_url.rstrip('/')}/v1/graph", tenant=tenant)
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"GET /v1/graph failed ({status}): {data}")
    for node in data.get("nodes") or []:
        if node.get("node_type") == "context" and node.get("path") == CONVERSATIONS_PATH:
            return str(node["id"])
    raise RuntimeError(
        f"Context '{CONVERSATIONS_PATH}' not found in /v1/graph for tenant '{tenant}'."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Send a Markdown test call fixture into Account & Prospect Conversations."
    )
    parser.add_argument(
        "fixture",
        nargs="?",
        default=None,
        help=f"Fixture path or stem under {FIXTURES_DIR} (default: {DEFAULT_FIXTURE}).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List available fixtures in scripts/fixtures/calls/.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse fixture and print the API payload without posting.",
    )
    parser.add_argument(
        "--unique",
        action="store_true",
        help="Append a UTC timestamp suffix to `key` so an existing call can be re-posted.",
    )
    parser.add_argument(
        "--api-url",
        default=DEFAULT_API_URL,
        help=f"API base URL (default: {DEFAULT_API_URL}).",
    )
    parser.add_argument(
        "--tenant",
        default=DEFAULT_TENANT,
        help=f"Tenant slug header X-Tenant-Slug (default: {DEFAULT_TENANT}).",
    )
    args = parser.parse_args(argv)

    if args.list:
        files = sorted(FIXTURES_DIR.glob("*.md"))
        if not files:
            print(f"No fixtures found in {FIXTURES_DIR}.")
            return 0
        for f in files:
            print(f.stem)
        return 0

    try:
        fixture_path = resolve_fixture_path(args.fixture)
        payload = load_fixture(fixture_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.unique:
        suffix = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
        payload["key"] = f"{payload['key']}-{suffix}"

    if args.dry_run:
        preview = dict(payload)
        md = preview["markdown"]
        preview["markdown"] = f"<{len(md)} chars, {len(md.splitlines())} lines>"
        print(f"[dry-run] Fixture: {fixture_path}")
        print(json.dumps(preview, indent=2))
        return 0

    try:
        conversations_id = find_conversations_context_id(args.api_url, args.tenant)
    except (RuntimeError, urllib.error.URLError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    url = f"{args.api_url.rstrip('/')}/v1/contexts/{conversations_id}/children"
    try:
        status, resp = _http_json("POST", url, tenant=args.tenant, body=payload)
    except urllib.error.URLError as exc:
        print(f"Error posting call: {exc}", file=sys.stderr)
        return 1

    if status == 409:
        print(
            f"Conflict (409): key '{payload['key']}' already exists in '{CONVERSATIONS_PATH}'. "
            "Run ./scripts/clear_dogfood.py first or pass --unique.",
            file=sys.stderr,
        )
        return 1
    if status not in (200, 201):
        print(f"Error: POST {url} returned {status}: {resp}", file=sys.stderr)
        return 1

    print(f"Posted test call from {fixture_path.name}")
    print(f"  context_id: {resp.get('id')}")
    print(f"  path:       {resp.get('path')}")
    print(f"  title:      {resp.get('title')}")
    if resp.get("current_version_id"):
        print(f"  version_id: {resp.get('current_version_id')}")
    print("Watch percolation with: docker logs -f aiorg-worker-1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
