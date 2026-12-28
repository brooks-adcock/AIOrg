# Approach — `26_12_16_supervisor`

## Overview

Implement the omnipotent **`Agent Supervisor` (`specialist.agent_supervisor`)** using a **Two-Tier Hybrid** architecture:
1. **Tier A (Synchronous 0-Token Hooks):** Immediately upsert deduplicated `node_flags` (`author_id = 'agent-supervisor'`) when `worried` or `terrified` SME configurations/prompts/wiring are committed (via MCP/chat `force: true` or REST drawer endpoints) or when an `agent_run` fails/blocks—and auto-address those flags when a subsequent clean version is committed or a run succeeds.
2. **Tier B (Omniscient Wave-Settled Reactive + Manual Worker Run):** Enqueue `agent_runs` for `agent-supervisor` when watched contexts change (immediately when no downstream `llm` wave is active, or once at the end of a DAG wave when the last `llm` run in the wave finishes) or when triggered manually via `POST /v1/agents/{id}/run`, with zero canvas edges (`source_keys = []`). Execute a structured cross-org LLM audit in `executor.py`, meter all supervision token burn to `usage_events` (`metadata.category = "supervision"`), and upsert/resolve `node_flags` across the graph.
3. **`Red Flags` Left-Nav Page & Non-Deletable Guardrails:** Make `Agent Supervisor` non-deletable across UI, REST, and MCP, and wire the left-nav **`Red Flags`** view (`RedFlagsView`) with a top **Agent Supervisor** live status, control (`Turn on/off`, `Run now`, `Stop`, `Inspect in Drawer`), and token-burn header above the filterable org-wide flags list.

## Delegation & Verification Rule (Hard Invariant)

Per the `delegate` skill and project quality rules:
1. **Implementation delegees never write their own tests.** Each implementation step is restricted to production code and documentation only.
2. **Independent spec-driven test delegees** write unit, integration, and Playwright E2E tests directly from this spec and `change_contract.json`.

## Where the Code Goes

### 1. Supervision Domain Module (`services/api/code/aiorg/supervisor.py` — create)
- **Constants & Identification:**
  - `SUPERVISOR_SLUG = "agent-supervisor"`
  - `SUPERVISOR_HANDLER_REF = "specialist.agent_supervisor"`
  - `WATCHED_CONTEXT_PATHS`:
    - `"raw/prospect-calls"` (`Account & Prospect Conversations`)
    - `"notes/cx-call-notes"`, `"notes/product-call-notes"`, `"notes/account-call-notes"` (`CX/Product/Account Call Notes`)
    - `"support/customer-issues"`, `"support/escalations"` (`Customer Issues`, `Escalations`)
    - `"raw/meetings"` (`Meeting Transcripts`)
    - `"crm/accounts"`, `"crm/opportunities"` (`Accounts`, `Opportunities`)
    - `"product/prds"`, `"engineering/stories"`, `"engineering/bugs"` (`PRDs`, `Stories`, `Bugs`)
    - `"enablement/sdr"`, `"enablement/ae"` (`SDR Enablement`, `AE Enablement`)
    - Plus any context with `node_kind == "guidance"` (`Product Strategy`, `Pricing & Packaging`, `Positioning & Tone`, `Architecture Standards`, `Account Manager Guidance`).
  - `is_supervisor_agent(row_or_slug)` helper returning `True` when `slug == "agent-supervisor"` or `handler_ref == "specialist.agent_supervisor"`.
- **Deduplicated Flag Lifecycle:**
  - `upsert_supervisor_flag(conn, *, tenant_id: UUID, agent_id: UUID | None = None, context_id: UUID | None = None, concern: str, suggested_template_ref: str | None = None, prefix_tag: str | None = None) -> dict[str, Any]`:
    - Validates `suggested_template_ref` against `node_templates(slug)` (setting `None` if not found so FK never fails).
    - Checks for an existing unaddressed (`addressed = false`) flag on the same `agent_id`/`context_id` with `author_type = 'agent'` and `author_id = 'agent-supervisor'` where either `lower(concern) = lower(%s)` or (`prefix_tag` is provided and `concern like prefix_tag || '%'`).
    - If found: updates `concern` and `suggested_template_ref` on that existing row and returns it.
    - Otherwise: inserts a new `node_flags` row (`id = uuid7()`, `author_type = 'agent'`, `author_id = 'agent-supervisor'`) and returns it.
  - `auto_address_supervisor_flags(conn, *, tenant_id: UUID, agent_id: UUID | None = None, context_id: UUID | None = None, prefix_tag: str | None = None, flag_ids: list[UUID] | None = None) -> int`:
    - Updates matching unaddressed `node_flags` rows (`author_type = 'agent'`, `author_id = 'agent-supervisor'`) to `addressed = true, addressed_by = 'agent-supervisor', addressed_at = now()`.
- **Tier A — Synchronous 0-Token Hooks:**
  - `record_sme_assessment_flag(conn, *, tenant_id: UUID, agent_id: UUID | None = None, context_id: UUID | None = None, assessment: str, advice: str, matched_templates: list[dict[str, Any]] | None = None) -> dict[str, Any] | None`:
    - If `assessment in ("worried", "terrified")` and `advice.strip()`:
      - Extracts `template_slug = matched_templates[0].get("template_ref") or matched_templates[0].get("slug")` if `matched_templates` is non-empty (note `_matched_templates` in `mcp_tools.py` uses key `"template_ref"`).
      - Calls `upsert_supervisor_flag` with `prefix_tag = "[SME "`, `concern = f"[SME {assessment.upper()}] {advice.strip()}"`, `suggested_template_ref = template_slug`.
    - Else if `assessment in ("solid", "good", "neutral")`:
      - Calls `auto_address_supervisor_flags` with `prefix_tag = "[SME "` on that `agent_id`/`context_id`.
  - `evaluate_and_record_sme_flag(conn, *, auth: AuthContext, tool_name: str, arguments: dict[str, Any], agent_id: UUID | None = None, context_id: UUID | None = None) -> dict[str, Any]`:
    - Lazily imports `_evaluate_sme_assessment` from `aiorg.mcp_tools` (avoiding circular imports with `aiorg.nodes`), evaluates `arguments` (normalized by `nodes.py` REST callers into `_evaluate_sme_assessment`'s expected `action`, `source_context_ids`, `output_context_ids`, `output_agent_ids`, `prompt`, `markdown`, `title`, etc. keys), and calls `record_sme_assessment_flag(...)`.
  - `record_run_health_flag(conn, *, tenant_id: UUID, agent_id: UUID, status: str, error_message: str | None = None) -> None`:
    - Ignore if `agent_id` is `agent-supervisor` itself.
    - If `status == "failed"`: calls `upsert_supervisor_flag` with `agent_id = agent_id`, `prefix_tag = "[Runtime]"`, `concern = f"[Runtime] Agent run failed after maximum attempts: {error_message or 'unknown error'}"`.
    - If `status == "blocked_upstream"`: calls `upsert_supervisor_flag` with `agent_id = agent_id`, `prefix_tag = "[Runtime]"`, `concern = "[Runtime] Agent run is blocked by a failed upstream dependency."` (invoked from `executor._block_downstream_pending` using `returning r.agent_id`).
    - If `status == "succeeded"`: calls `auto_address_supervisor_flags` with `agent_id = agent_id`, `prefix_tag = "[Runtime]"`.
- **Tier B — Wave-Settled Reactive Enqueue & Specialist Run Executor:**
  - `enqueue_supervisor_for_commit_if_idle(cur, *, tenant_id: UUID, context_id: UUID, parent_context_id: UUID | None, has_downstream_wave: bool) -> None`:
    - Called at the end of `commit._mark_wave`.
    - Checks if the committed `context_id` or `parent_context_id` matches `WATCHED_CONTEXT_PATHS` or `node_kind == 'guidance'`.
    - If `has_downstream_wave` is `False` and there are zero currently `pending` or `running` non-supervisor `agent_runs` for `tenant_id`, enqueues/coalesces a `pending` `agent_runs` row for `agent-supervisor` (when `is_enabled = true` and `trigger_mode = 'reactive'`, using `trigger_reason = 'commit'`, `has_direct_change = true`, `run_after = now() + make_interval(secs => debounce_seconds)`).
  - `enqueue_supervisor_if_wave_settled(conn, *, tenant_id: UUID, finished_agent_id: UUID) -> None`:
    - Called at the end of `executor.execute_agent_run` when a non-supervisor agent finishes (`succeeded`, `skipped_noop`, or `failed`).
    - If zero `pending` or `running` `agent_runs` remain for `tenant_id`, and `agent-supervisor` is enabled (`is_enabled = true`, `trigger_mode = 'reactive'`), checks if any `context_versions` on watched contexts were created after `coalesce(last_supervisor_run.started_at, '-infinity'::timestamptz)`. If so, enqueues a single `pending` `agent_runs` row for `agent-supervisor` (`trigger_reason = 'commit'`, `has_direct_change = true`, `run_after = now() + make_interval(secs => debounce_seconds)`).
  - `execute_supervisor_run(run: dict[str, Any], *, provider: LlmProvider | None = None) -> dict[str, Any]`:
    - Checks cooperative cancellation (`_check_run_still_active`).
    - Loads a compact omniscient tenant snapshot:
      - Active graph nodes (`agents` and root `contexts` with IDs, slugs/paths, titles, departments).
      - Latest items/versions from watched contexts (`Account & Prospect Conversations`, `Call Notes`, `Customer Issues`, `Escalations`, `Meeting Transcripts`, `PRDs`, `Stories`, `SDR/AE Enablement`, and `Guidance` docs).
      - Current CRM `Accounts` and `Opportunities` rows (`name`, `lifecycle_stage`, `arr_cents`, `renewal_date`, `health_score`, `relationship_status`, `stage`, `amount_cents`, `probability_pct`, `close_date`, `blockers`, `next_step`).
      - Currently open `node_flags` across the tenant.
    - Updates the running status message on `agent_runs` (e.g., `"Auditing organization contexts, CRM, and guidance"`).
    - Invokes `LlmProvider.invoke` with `SUPERVISOR_SYSTEM_PROMPT`, `output_schema = SUPERVISOR_OUTPUT_SCHEMA`, and `metadata = {"agent_slug": "agent-supervisor", "agent_name": "Agent Supervisor", "run_id": str(run_id), "category": "supervision"}`:
      ```json
      {
        "summary": "Audited recent calls, meetings, CRM, and guidance; raised 1 red flag.",
        "raise_flags": [
          {
            "target_type": "agent|context",
            "target_key": "<agent slug or context path or UUID>",
            "concern": "<actionable red-flag description>",
            "suggested_template_ref": "<optional template slug or null>"
          }
        ],
        "resolve_flag_ids": ["<uuid>"]
      }
      ```
    - Immediately records LLM input and output tokens in `usage_events` via `usage_meter.record` with `source_type = "agent_run"`, `source_id = run_id`, `agent_id = agent_id`, `agent_version_id = agent_version_id`, and `metadata = {"category": "supervision", "agent_slug": "agent-supervisor"}`, and updates `agent_runs` (`model`, `input_tokens`, `output_tokens`, `cost_usd`).
    - Resolves each entry in `raise_flags` to a root `context_id` or `agent_id` (matching UUID, agent `slug`/title, context `path`/title, or child context's `parent_context_id` so flags attach to canvas-visible nodes or child contexts cleanly—preferring the root collection/document context when a child item is matched so the canvas card badge `openFlags` increments visibly!) and calls `upsert_supervisor_flag(...)`.
    - Marks any valid UUIDs in `resolve_flag_ids` addressed via `auto_address_supervisor_flags(...)`.
    - Marks `agent_runs` `status = 'succeeded'`, `completed_nodelet_count = nodelet_count`, `error_message = summary`, `finished_at = now()`, and returns `{"status": "succeeded", "run_id": str(run_id), "raised_flag_ids": [...], "resolved_count": ..., "summary": summary}`.
- **Supervisor Status & Telemetry Summary (`get_supervisor_status_summary(conn, *, auth: AuthContext) -> dict[str, Any]`):**
  - Queries the tenant's `agent-supervisor` row, its latest 10 `agent_runs`, open/addressed flag counts, and cumulative `usage_events` (`where tenant_id = %s and (agent_id = %s or metadata->>'category' = 'supervision')`), returning:
    ```json
    {
      "id": "<uuid>",
      "slug": "agent-supervisor",
      "name": "Agent Supervisor",
      "description": "Continuously monitors prompts, configurations, runs, calls, meetings, and CRM state across the organization",
      "department": "operations",
      "is_enabled": true,
      "status": "succeeded",
      "effective_permission": "admin",
      "open_flag_count": 3,
      "addressed_flag_count": 1,
      "latest_run": {
        "id": "<uuid>",
        "status": "succeeded",
        "trigger_reason": "manual",
        "summary": "Audited organization state; raised 1 red flag.",
        "input_tokens": 420,
        "output_tokens": 110,
        "cost_usd": "0.002910",
        "started_at": "...",
        "finished_at": "...",
        "created_at": "..."
      },
      "usage": {
        "run_count": 1,
        "input_tokens": 420,
        "output_tokens": 110,
        "total_tokens": 530,
        "total_cost_usd": "0.002910"
      }
    }
    ```

### 2. Deterministic Offline Provider Support (`services/api/code/aiorg/llm.py` — modify)
- In `LocalDeterministicProvider.invoke`:
  - Detect when `request.metadata.get("agent_slug") == "agent-supervisor"` (or `request.output_schema` has `"raise_flags"` in `properties`).
  - Inspect `user_text` (the snapshot passed to `Agent Supervisor`) deterministically:
    - If `user_text` contains churn/cancellation threat signals (e.g., `"cancel"`, `"churn"`, `"termination"`, `"switching to"`, `"evaluate competitor"` in recent calls/notes/issues), emit a `raise_flags` item targeting `"crm/accounts"` (or `"raw/prospect-calls"` if `crm/accounts` is absent) with a clear `[Churn Risk]` concern referencing the account/call content.
    - If `user_text` contains off-script discount/SLA commitment signals (e.g., `"50% discount"`, `"custom sla"`, `"unapproved discount"`, `"promised feature"`), emit a `raise_flags` item targeting `"enablement/sdr"` (or `"raw/prospect-calls"`) with an `[Off-Script Commitment]` concern.
    - If `user_text` contains meeting/strategy drift signals (e.g., `"pivot"`, `"deprecate"`, `"pricing change"`, `"enterprise-only"` in `raw/meetings` not reflected in `guidance/product-strategy` or `guidance/pricing-packaging`), emit a `raise_flags` item targeting `"guidance/product-strategy"` (or `"raw/meetings"`) with a `[Guidance Drift]` concern.
    - If none of the above trigger and no flags are raised, return `raise_flags: []` with `"summary": "Audited organization state; no new red flags detected."`.
  - Return realistic token counts (`input_tokens = 320`, `output_tokens = 95`, `cost_usd = Decimal("0.002385")`).

### 3. Seed, Guardrails & REST/MCP Hook Wiring (`services/api/code/`)
- `services/api/code/aiorg/seed.py` (modify):
  - Change the `supervisor` entry in `agent_specs` (around line 1109):
    - `"subtitle": "Continuously monitors prompts, configurations, runs, calls, meetings, and CRM state across the organization"`
    - `"status": "succeeded"`
    - `"source_keys": []` (was `["meetings"]`)
  - In `_ensure_stub_agent` (and/or `_ensure_agent_sources_and_dependencies`):
    - Ensure `agent-supervisor` has `is_enabled = True` on initial insert and when `populate_sample_data = True` (preserving user `is_enabled = False` across idempotent `seed_dogfood()` refreshes, matching `llm` agents), `trigger_mode = "reactive"`, `debounce_seconds = 2`.
    - Explicitly delete any `agent_version_sources`, `agent_version_outputs`, and `agent_dependencies` rows belonging to `agent-supervisor` so both fresh seeds and existing databases have zero canvas edges on `Agent Supervisor`.
- `services/api/code/aiorg/nodes.py` & `services/api/code/handlers/nodes.py` (modify):
  - **`delete_agent`:** If `agent["slug"] == "agent-supervisor"` or active version `handler_ref == "specialist.agent_supervisor"`, raise `NodeValidationError("Agent Supervisor is a platform-managed singleton and cannot be deleted")` (`400`).
  - **`create_agent_version` & `revert_agent_version`:** Reject version mutations on `agent-supervisor` with `NodeValidationError("Agent Supervisor configuration is platform-managed and read-only")` (`400`).
  - **`put_agent_connections`, `put_context_connections`, & `_validate_and_write_agent_wiring`:** If target agent is `agent-supervisor`, or any context connection references `agent-supervisor`, or another agent sets `target_agent_id == supervisor_id`, raise `NodeValidationError("Agent Supervisor watches the entire organization implicitly and cannot be wired to specific nodes")` (`400`).
  - **`trigger_agent_run`:** Allow running when `agent["executor_kind"] == "llm"` OR `agent["handler_ref"] == "specialist.agent_supervisor"` OR `agent["slug"] == "agent-supervisor"`.
  - **`_run_status_message`:** When `status == "succeeded"` and `change_summary` is empty, fall back to `row.get("error_message")` before `"Completed (no output changes)"` so `Agent Supervisor`'s audit summary displays in `NodeDrawer` → `Status` (while `_run_error_message` continues returning `None` for `succeeded`).
  - **REST Drawer Tier-A SME Hooks:**
    - In `create_agent`, `create_agent_version`, and `put_agent_connections`: accept `_skip_sme_flag: bool = False`; when `False`, after committing, normalize the REST body/wiring to `_evaluate_sme_assessment` argument shape (`action`, `source_context_ids`, `output_context_ids`, `output_agent_ids`, `prompt`, `name`, `description`, etc.) and call `supervisor.evaluate_and_record_sme_flag(conn, auth=auth, tool_name="mutate_agent", arguments=..., agent_id=agent_id)`.
    - In `create_context`, `create_context_version`, and `upsert_collection_child`: accept `_skip_sme_flag: bool = False`; when `False`, after committing, normalize to `_evaluate_sme_assessment` shape (`action`, `title`, `node_kind`, `collection_mode`, `markdown`, etc.) and call `supervisor.evaluate_and_record_sme_flag(conn, auth=auth, tool_name="mutate_context", arguments=..., context_id=...)`.
  - **`GET /v1/flags` (`handlers/nodes.py`):** Return `{"flags": flags, "supervisor": get_supervisor_status_summary(conn, auth=auth)}`.
- `services/api/code/aiorg/mcp_tools.py` (modify):
  - In `_evaluate_sme_assessment`: when `tool_name == "mutate_agent"` and `action == "delete"` and the target agent is `agent-supervisor`, upgrade assessment to `"terrified"` with advice `"Agent Supervisor is a platform-managed singleton and cannot be deleted."`.
  - In `_handle_mutate_agent` and `_handle_mutate_context`: pass `_skip_sme_flag=True` to the delegated `nodes.*` functions so SME flags are not evaluated twice, and when `_apply_sme_gate` returns `applied is True`, call `supervisor.record_sme_assessment_flag(conn, tenant_id=auth.tenant_id, agent_id=..., context_id=..., assessment=result["assessment"], advice=result["advice"], matched_templates=result.get("matched_templates"))`.

### 4. Frontend UI (`services/ui/code/src/`)
- `services/ui/code/src/components/app-shell.tsx` & `services/ui/code/src/App.tsx` (modify):
  - Extend `AppView` union with `'flags'`: `export type AppView = 'map' | 'secrets' | 'flags' | 'crm' | 'reports' | 'access'`.
  - In `NAV`: `{ icon: FlagIcon, label: 'Red Flags', view: 'flags' }`, and `SUBTITLE.flags = 'Red Flags'`.
  - In `App.tsx`: render `<RedFlagsView onOpenNode={(node) => openNodeInDrawer(node, { ensureMap: true })} />` when `activeView === 'flags'`, and allow `onNavigateView` from `ChatSidebar` to navigate to `'flags'`.
  - In `handleChatUiEffects`: when `keys` includes `'flags'` or `'graph'` or `'agents'` or `'contexts'`, invalidate `['flags']` as well.
- `services/ui/code/src/components/flags/red-flags-view.tsx` (create):
  - Uses only design tokens (`bg-card`, `text-foreground`, `text-muted-foreground`, `border-border`, `<StatusBadge />`, `<Badge />`, `<Button />`, `<Card />`, etc. — zero raw hex or arbitrary Tailwind values).
  - **Top Card (`data-testid="supervisor-status-card"`):**
    - Header with `Agent Supervisor` title, `Specialist` badge, `<StatusBadge status={supervisor.is_enabled ? supervisor.status : 'off'} />`, and description.
    - Action buttons:
      - `data-testid="supervisor-run-now-btn"` (**Run now**, enabled when `supervisor.is_enabled` and user has `edit`/`admin`).
      - `data-testid="supervisor-stop-btn"` (**Stop**, shown when `supervisor.status` is `'pending'` or `'running'`).
      - `data-testid="supervisor-toggle-enabled-btn"` (**Turn off** / **Turn on**, enabled when user has `admin`).
      - `data-testid="supervisor-open-drawer-btn"` (**Inspect in Drawer**, opens `Agent Supervisor` on the `Operational Map`).
    - Telemetry strip showing:
      - **Open Red Flags** (`supervisor.open_flag_count`)
      - **Last Run Summary** (`supervisor.latest_run?.summary` or `'No runs yet'`)
      - **Supervision Tokens** (`data-testid="supervisor-total-tokens"`, formatted `supervisor.usage.total_tokens`)
      - **Supervision Spend** (`data-testid="supervisor-total-cost"`, formatted `$${Number(supervisor.usage.total_cost_usd).toFixed(4)}` across `${supervisor.usage.run_count} runs`)
  - **Filter Bar & Flags List:**
    - Status tabs/buttons (`data-testid="flags-filter-open"`, `data-testid="flags-filter-addressed"`, `data-testid="flags-filter-all"`, defaulting to `'open'`).
    - Department filter `<select>` (`data-testid="flags-filter-department"`) and Author filter `<select>` (`data-testid="flags-filter-author"`).
    - Flag cards (`data-testid="red-flag-card"`):
      - Concern text, `Open` (`destructive`) / `Addressed` (`secondary`) badge, target node pill (`node_title`, department, kind), author (`agent:agent-supervisor` or `human:...`), and optional `suggested_template_ref` badge.
      - **Open on Map** button (`data-testid="flag-open-node-btn"`) that calls `onOpenNode` to jump to `Operational Map` and open `NodeDrawer` on that node.
      - **Mark addressed** / **Reopen** button (`data-testid="flag-toggle-addressed-btn"`) calling `PATCH /v1/flags/{flag.id}` and invalidating `['flags']` and `['graph']`.
- `services/ui/code/src/components/graph/node-drawer.tsx` (modify):
  - Identify supervisor via `const isSupervisor = detail?.node_type === 'agent' && (detail.slug === 'agent-supervisor' || detail.configure.handler_ref === 'specialist.agent_supervisor' || Boolean(detail.configure.read_only))`.
  - In `node-drawer-actions-btn` dropdown: only render the `DropdownMenuSeparator` + `Delete node` `DropdownMenuItem` when `!isSupervisor`.
  - In `AgentStatusTab`: set `canRunNow = (detail.executor_kind === 'llm' || detail.slug === 'agent-supervisor' || detail.configure.handler_ref === 'specialist.agent_supervisor') && (detail.effective_permission === 'edit' || detail.effective_permission === 'admin')`.
  - In `<TabsContent value="connections">`: when `detail.node_type === 'agent' && (detail.slug === 'agent-supervisor' || detail.configure.handler_ref === 'specialist.agent_supervisor')`, render `<ReadOnlyNotice title="Omniscient Supervision (no explicit edges)" body="Agent Supervisor automatically monitors prompts, configurations, runs, conversations, meetings, CRM state, and guidance across the entire organization without explicit graph connections." />`.

## Interface Changes

- `GET /v1/flags`: Non-breaking additive field `"supervisor": {...}` alongside existing `"flags": [...]`.
- `DELETE /v1/agents/{agent_id}` & MCP `mutate_agent(action="delete")`: Rejects `agent-supervisor` with `400 Bad Request` (`NodeValidationError`).
- `PUT /v1/agents/{agent_id}/connections` & `PUT /v1/contexts/{context_id}/connections`: Rejects wiring `agent-supervisor` with `400 Bad Request` (`NodeValidationError`).
- `POST /v1/agents/{agent_id}/run`: Now accepts `agent-supervisor` (`specialist.agent_supervisor`) in addition to `executor_kind == 'llm'`.

## Patterns Followed

- Reuses `node_flags`, `agent_runs`, `usage_events` (`UsageMeter.record`), `LlmProvider`, and `_evaluate_sme_assessment` with zero new tables or migrations.
- Uses existing design tokens in `services/ui/code/src/index.css` (`scripts/check-tokens.mjs` enforced by `npm run lint`).

## What This Alters in `docs/`

- `docs/prd/prd.md`, `docs/prd/nodes.md`, `docs/architecture/api_contract.md`, `docs/architecture/agent_runtime.md`, and `docs/decisions.md` updated in Step 3A.

## Open Questions

— (None; all architecture and scope decisions are locked.)
