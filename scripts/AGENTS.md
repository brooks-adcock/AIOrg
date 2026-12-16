# Scripts

Host-side helpers for dogfood development and live subgraph testing. They are not part of a service image; run them from the repo root (or via `docker exec` into `aiorg-api-1` when the script needs Postgres/`aiorg`).

- `fixtures/` holds Markdown call fixtures (YAML frontmatter + transcript body) used by `send_test_call.py`.
- Scripts that touch Postgres (`turn_on_some.py`, `clear_dogfood.py`) re-exec themselves inside `aiorg-api-1` when `aiorg` is not importable on the host. Prefer a running stack (`./dev_start.sh`).

## Scripts

- `send_test_call.py` — posts a fixture from `fixtures/calls/` into `raw/prospect-calls` via the API so enabled downstream agents percolate. Stdlib only; talks to `http://localhost:8888` by default. Use `--list`, `--dry-run`, or `--unique`.
- `turn_on_some.py` — sets `is_enabled` on every top-level dogfood agent (by slug) and context (by path) from the `NODES` dict in the file. Disabling an agent also cancels its `pending`/`running` runs. Use `--dry-run` to preview.
- `clear_dogfood.py` — clears dogfood test content (collection children, non-guidance document versions, archived contexts, runs/sessions/usage) while preserving graph structure, guidance, agents, wiring, and `is_enabled`. Use `--dry-run` to preview counts.
- `test_mcp_and_api_client.py` — stdlib-only end-to-end harness simulating an external MCP OAuth 2.1 + PKCE client (`/mcp` JSON-RPC) and external REST script (`Bearer aiorg_pat_...`). Exercises discovery, PKCE token exchange + refresh rotation, all 12 MCP tools (including SME-gated `mutate_context`), tenant `mcp_policy` / `api_policy` toggles, and grant/key revocation. Defaults to `http://localhost:8888` and dogfood `dev-admin`; use `--base-url` and `--tenant` to target another stack or tenant.

Typical dogfood Ear loop: edit `NODES` in `turn_on_some.py` → apply → `clear_dogfood.py` if needed → `send_test_call.py` → watch the worker / UI Status tab.