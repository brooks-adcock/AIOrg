# API Contract

Authoritative HTTP REST contract for `services/api` (FastAPI on `:8888` locally; API Gateway → Lambda in AWS). Pairs with [`data_model.mmd`](./data_model.mmd), [`data_dictionary.md`](./data_dictionary.md), [`data_architecture.md`](./data_architecture.md), and [`auth.md`](./auth.md).

---

## 1. Conventions & Core Invariants

### A. Authentication & Tenant Context
- **Authenticated Control-Plane Routes (`/v1/*`):** Resolved through `get_auth_context` and executed on Postgres as `app_user` with `SET LOCAL app.current_tenant_id = '<tenant_uuid>'`.
  - **Production (`AUTH_MODE=auth0`):** Expects `Authorization: Bearer <jwt>` (Auth0 RS256 token carrying `org_id` and `sub`).
  - **Local Development (`AUTH_MODE=dev_bypass`, rejected if `APP_ENV=prod`):** Resolves tenant from `X-Tenant-Slug` (default `dogfood`), user from `X-Dev-User-Id` (default `dev-admin`), and optional group override from `X-Dev-Group-Slug`.
  - **Tier-2 bearer tokens (any `AUTH_MODE`):** `Authorization: Bearer aiorg_mcp_…` (MCP OAuth access token) or `aiorg_pat_…` (Personal API Key). Resolves tenant + `actor_id` via `SECURITY DEFINER` hash lookups; populates `token_scope` and `auth_channel`. See [`auth.md`](./auth.md).
  - **`read_only` token guard:** Mutating verbs on `/v1/*` return `403` except `POST /mcp` (JSON-RPC write tools still blocked per-tool).
- **Public / Unauthenticated Routes:**
  - `/healthz`, `/v1/health`
  - `GET /v1/auth/config` (auth mode, Auth0 SPA identifiers, `allow_self_signup`, `default_starter_tokens`, `available_blueprints`)
  - `GET /.well-known/oauth-protected-resource`, `GET /.well-known/oauth-authorization-server`
  - `POST /v1/oauth/register`, `GET /v1/oauth/authorize` (redirect to UI consent), `POST /v1/oauth/token`
  - `/v1/embed/sessions` and `/v1/embed/sessions/{session_id}/complete` (authenticated via `embed_key` + CORS `Origin` allowlist + per-IP token bucket; tenant **`402 Payment Required`** when embed tenant allowance is exhausted)
  - `/v1/webhooks/tavus` (authenticated via HMAC-SHA256 `X-Tavus-Signature`)
  - `POST /v1/webhooks/stripe` (authenticated via `Stripe-Signature` HMAC; idempotent ledger via `billing_ledger_entries.stripe_event_id`)
- **Session-authenticated OAuth consent (browser UI):** `GET /v1/oauth/authorize-info`, `POST /v1/oauth/authorize` require the same session/dev headers or JWT as other `/v1/*` routes.
- **MCP JSON-RPC:** `POST /mcp` requires `Bearer` (`aiorg_mcp_…` or `aiorg_pat_…`). `401` responses include `WWW-Authenticate: Bearer resource_metadata="{PUBLIC_API_BASE_URL}/.well-known/oauth-protected-resource"`; CORS exposes `WWW-Authenticate` and `Mcp-Session-Id` (`services/api/code/app.py`).

### B. Resource Addressing (No Polymorphic `/v1/nodes` or `/items` Routes)
Every canvas node is either an **`agent`** (`agents` table) or a **`context`** (`contexts` table):
- Agents are addressed at `/v1/agents/{agent_id}`.
- Top-level contexts (`document`, `collection`, `guidance`) and collection child contexts (`parent_context_id IS NOT NULL`) are addressed at `/v1/contexts/{context_id}`.
- Collection children are listed and created at `/v1/contexts/{collection_id}/children` and read/edited via `/v1/contexts/{child_id}`.

### C. Versioned Graph Wiring Invariant
Because `agent_version_sources` (`Context → Agent`) and `agent_version_outputs` (`Agent → Context` and `Agent → Agent`) reference `agent_version_id`, **every change to an agent's prompt, model, config, or connections mints a new immutable `agent_versions` row** and updates `agents.active_version_id`. Mutating `agent_version_sources` or `agent_version_outputs` in place on an existing version is forbidden so the graph topology remains time-versioned and roll-backable.

### D. 4-Level RBAC Enforcement (`minimum < view < edit < admin`)
- **`minimum`:** Node appears in `GET /v1/graph` (card metadata + edges only). Calling `GET /v1/agents/{id}` or `GET /v1/contexts/{id}` returns `403 Forbidden`.
- **`view`:** May call `GET` endpoints for node detail, versions, runs/sessions, connections, flags, and children. Mutation endpoints return `403 Forbidden`.
- **`edit`:** May update node `name`/`description`, create new `agent_versions` or `context_versions`, rewire `connections`, bind existing `Connection Secrets`, and create/address `node_flags`.
- **`admin`:** Full `edit` rights plus toggling `is_enabled` and modifying node-level RBAC (`PUT /v1/agents/{id}/access`, `PUT /v1/contexts/{id}/access`).
- **Group-Based Tenant Capabilities (`is_tenant_admin`, `can_manage_secrets` on `rbac_groups`):**
  - Any number of users can be added to a group (`rbac_group_members`) with `is_tenant_admin = true` (which grants `/v1/rbac/*` `Users & Access` management and implies `can_manage_secrets = true`) or `can_manage_secrets = true` (which grants full `Connection Secrets` management on `/v1/secrets*` without requiring full org-admin rights).
  - **Permission-Scoped Payloads:** Endpoints like `GET /v1/secrets` tailor their response to the caller's permission level — callers with `can_manage_secrets` receive the full management record (`id`, `name`, `connector_type`, `masked_hint`, `metadata`, `used_by`, `created_at`, `updated_at`), whereas lower-permission callers (`view`/`edit` on a Connector node) receive only the minimal selector fields (`id`, `name`, `connector_type`).

### E. Standard Error Envelope
All `4xx`/`5xx` responses return FastAPI's standard JSON error payload:
```json
{
  "detail": "Human-readable error reason"
}
```
Common status codes:
- `400 Bad Request` — Invalid payload, self-loop edge, cycle detected in `agent_dependencies`, violating context write rules (e.g. wiring an agent output to a `guidance` context), enabling a `python_connector` whose active version has no bound `connection_id`, or violating **`Agent Supervisor` platform guardrails** (`NodeValidationError` detail string): deleting the supervisor, minting/reverting its versions, wiring it as an upstream/downstream graph target, or targeting it via another agent's `target_agent_id`.
- `401 Unauthorized` — Missing/invalid JWT or webhook signature.
- `402 Payment Required` — Tenant **AIOrg Token** allowance exhausted or billing gate tripped (`tenants.token_balance <= 0`, `tenants.status != 'active'`, or optional `monthly_token_budget` cap). Returned on `POST /v1/agents/{id}/run`, `POST /v1/chat/threads/{thread_id}/messages` (`stream=true` and `stream=false`), and `POST /v1/embed/sessions` (and before worker LLM invocation on depleted tenants).
- `403 Forbidden` — Insufficient RBAC permission level (`minimum`/`view`/`edit`/`admin`) or disallowed embed `Origin`.
- `404 Not Found` — Target resource does not exist in caller's tenant.
- `409 Conflict` — Single-writer conflict on a `document` context, locked Salesforce commercial field edit, or deleting a `Connection Secret` currently bound to an agent.
- `422 Unprocessable Entity` — Schema validation failure.
- `429 Too Many Requests` — Embed session rate limit exceeded.

---

## 2. Endpoint Summary

| Area | Method & Path | Min Permission | Purpose |
|---|---|---|---|
| **Health & Dev** | `GET /healthz`, `GET /v1/health` | Public | Database connectivity healthcheck |
| | `POST /v1/seed/dogfood` | Dev only | Idempotently seed the `dogfood` tenant (optional `{"reset": true}` body); **`403`** when `X-Tenant-Slug` is present and not `dogfood`, or in production |
| **Auth & Onboarding** | `GET /v1/auth/config` | Public | SPA bootstrap: `auth_mode`, Auth0 domain/client/audience, signup settings, blueprint catalog |
| | `GET /v1/auth/me` | Session (`get_me_context`) | Caller identity + RBAC summary; `needs_onboarding: true` when authenticated without `org_id` |
| | `GET /v1/auth/dev-personas` | `dev_bypass` only (`404` in `auth0`) | Active tenants + preset personas for header Dev Switcher |
| | `POST /v1/onboarding/tenant` | `get_onboarding_principal` | Self-serve tenant create when `allow_self_signup = true` (`403` during EA default) |
| **Graph Canvas** | `GET /v1/graph` | `minimum` | Load all canvas nodes (`context` + `agent`), relational edges, flags summary, and caller's effective permission per node |
| | `PUT /v1/graph/positions` | `view` | Persist `(x, y)` coordinates for canvas nodes |
| | `PUT /v1/graph/routes` | `view` | Persist custom edge waypoint coordinates |
| **Agents** | `POST /v1/agents` | Swimlane `admin` | Create a new agent/connector/specialist node (`agents` + initial `agent_version` v1 + optional wiring & canvas coordinates) |
| | `GET /v1/agents/{agent_id}` | `view` | Full 5-tab drawer payload (`Configure`, `Status`, `Connections`, `Flags`, `Access`) |
| | `PATCH /v1/agents/{agent_id}` | `edit` (`admin` for `is_enabled`) | Update shared spine (`name`, `description`, `department`, `is_enabled`) |
| | `DELETE /v1/agents/{agent_id}` | `admin` | Delete an agent node, detaching any upstream `target_agent_id` edges and cleaning up layout coordinates |
| | `POST /v1/agents/{agent_id}/coedit` | `edit` | Generate a non-persisted draft (`prompt`, `model`, `allow_internet_access`, `config`) via template or chat instruction |
| | `POST /v1/agents/{agent_id}/run` | `edit` | Enqueue an immediate manual run for an enabled `llm` agent or `Agent Supervisor` (`specialist.agent_supervisor`) (`202 Accepted`; **`402`** when tenant token allowance is exhausted) |
| | `POST /v1/agents/{agent_id}/stop` | `edit` | Cancel any `pending` or `running` runs on the agent (`200 OK`) |
| | `GET /v1/agents/{agent_id}/versions` | `view` | List version history (`agent_versions`) for this agent |
| | `POST /v1/agents/{agent_id}/versions` | `edit` | Mint and activate a new `agent_version` (cloning current inputs/outputs) |
| | `GET /v1/agents/{agent_id}/versions/{version_id}` | `view` | Read full snapshot of a specific `agent_version` (including its `inputs` and `outputs` wiring) |
| | `POST /v1/agents/{agent_id}/versions/{version_id}/revert` | `edit` | Roll back agent to `version_id` by minting and activating a new `agent_version` cloned from `version_id` |
| | `GET /v1/agents/{agent_id}/connections` | `view` | Read active `inputs` (`agent_version_sources`) and `outputs` (`agent_version_outputs`) for this agent |
| | `PUT /v1/agents/{agent_id}/connections` | `edit` | Mint and activate a new `agent_version` with updated `inputs` (`agent_version_sources`) and `outputs` (`agent_version_outputs`) |
| | `GET /v1/agents/{agent_id}/access` | `view` | Read resolved RBAC rules (`swimlane_permission`, `node_permission`, `effective_permission`) across all tenant groups for this agent |
| | `PUT /v1/agents/{agent_id}/access` | `admin` | Replace node-level RBAC overrides (`rbac_node_permissions`) for this agent |
| | `GET /v1/agents/{agent_id}/config` | `view` | Read active `agent_version` config (used by specialist config UIs) |
| | `PUT /v1/agents/{agent_id}/config` | `edit` | Mint and activate a new `agent_version` with updated `config` JSON |
| | `GET /v1/agents/{agent_id}/sessions` | `view` | List recent interactive `agent_sessions` for a specialist agent |
| **Contexts** | `POST /v1/contexts` | Swimlane `admin` | Create a new top-level context node (`document`, `collection`, or `guidance`, with initial `context_version` v1 for `document`/`guidance`) |
| | `GET /v1/contexts/{context_id}` | `view` | Full 5-tab drawer + expand payload (`properties`, `markdown`, `versions`, `children`, `status`, `connections`, `flags`, `access`) |
| | `PATCH /v1/contexts/{context_id}` | `edit` (`admin` for `is_enabled`) | Update shared spine (`title`/`name`, `description`, `department`, `is_enabled`) and/or commit a new `context_version` (`properties` + `markdown`) |
| | `DELETE /v1/contexts/{context_id}` | `admin` | Remove a context node (archiving its version history for causal provenance while detaching active agent edges and layout coordinates) |
| | `GET /v1/contexts/{context_id}/versions` | `view` | List version history (`context_versions`) for this context |
| | `POST /v1/contexts/{context_id}/versions` | `edit` | Commit a new `context_version` (`properties` + `markdown` + `change_summary`) |
| | `GET /v1/contexts/{context_id}/versions/{version_id}` | `view` | Read full snapshot of a specific `context_version` (`properties`, `markdown`, causal `sources`, and `citations`) |
| | `POST /v1/contexts/{context_id}/versions/{version_id}/revert` | `edit` | Revert context to `version_id` by committing a new head `context_version` (`reverted_to_version_id = version_id`) |
| | `GET /v1/contexts/{context_id}/connections` | `view` | Read upstream writer agents (`inputs`) and downstream reader agents (`outputs`) for this context |
| | `PUT /v1/contexts/{context_id}/connections` | `edit` | Rewire upstream writer agents (`inputs`) and downstream reader agents (`outputs`) by minting new `agent_versions` on affected agents |
| | `GET /v1/contexts/{context_id}/access` | `view` | Read resolved RBAC rules (`swimlane_permission`, `node_permission`, `effective_permission`) across all tenant groups for this context |
| | `PUT /v1/contexts/{context_id}/access` | `admin` | Replace node-level RBAC overrides (`rbac_node_permissions`) for this context |
| | `GET /v1/contexts/{context_id}/children` | `view` | List child `contexts` inside a `collection` context |
| | `POST /v1/contexts/{context_id}/children` | `edit` | Create or keyed-upsert a child `context` (`properties` + `markdown`) inside a `collection` |
| **Templates & Models** | `GET /v1/templates` | `view` | List global `node_templates` for the Node Creation Wizard (optional filters: `target_type`, `executor_kind`, `context_node_kind`, `target_connector_type`, `direction`) |
| | `GET /v1/models` | `view` | List platform-curated LLM models available for `llm` agents |
| **Red Flags** | `GET /v1/flags` | `view` | List `node_flags` across the tenant (filterable by `addressed`, `agent_id`, `context_id`) plus live `Agent Supervisor` status and supervision usage telemetry |
| | `POST /v1/flags` | `edit` | Create a new Red Flag on an `agent_id` or `context_id` |
| | `PATCH /v1/flags/{flag_id}` | `edit` | Mark a flag addressed (`addressed = true`, sets `addressed_by` and `addressed_at`) or reopen it |
| **Users & Access (RBAC)** | `GET /v1/rbac/me` | Authenticated | Return caller's identity, `is_admin`, group memberships, and swimlane permissions |
| | `GET /v1/rbac/users` | Authenticated | Team directory: `tenant_users` + group badges |
| | `DELETE /v1/rbac/users/{user_id}` | Tenant Admin | Remove member; revokes Auth0 org membership, MCP grants, PATs; last-admin guard → `400` |
| | `GET /v1/rbac/invitations` | Authenticated | Pending/historical `tenant_invitations` |
| | `POST /v1/rbac/invitations` | Tenant Admin | Invite by email + `group_ids` (Auth0 Organization invitation) |
| | `DELETE /v1/rbac/invitations/{invitation_id}` | Tenant Admin | Revoke pending invitation |
| | `GET /v1/rbac/sso-connections` | Authenticated | List Enterprise SSO connections for the tenant |
| | `POST /v1/rbac/sso-connections` | Tenant Admin | Create/link Auth0 Organization SSO connection (may return self-service `ticket_url`) |
| | `PATCH /v1/rbac/sso-connections/{connection_id}` | Tenant Admin | Update connection settings/status |
| | `DELETE /v1/rbac/sso-connections/{connection_id}` | Tenant Admin | Delete connection |
| | `GET /v1/rbac/groups` | `view` | List tenant `rbac_groups`, members, and `rbac_swimlane_permissions` |
| | `POST /v1/rbac/groups` | Tenant Admin | Create a new `rbac_groups` row with optional `idp_group_name` and swimlane rules |
| | `PATCH /v1/rbac/groups/{group_id}` | Tenant Admin | Update group metadata, members, or swimlane permissions |
| | `DELETE /v1/rbac/groups/{group_id}` | Tenant Admin | Delete a custom group (`admins` group cannot be deleted) |
| **Connection Secrets** | `GET /v1/secrets` | `view` (minimal) / `can_manage_secrets` (full) | List `connector_connections` (optional `?connector_type=`). Returns full metadata (`masked_hint`, `metadata`, `used_by`) for `can_manage_secrets` users and minimal selector fields (`id`, `name`, `connector_type`) for standard `view`/`edit` users |
| | `POST /v1/secrets` | `can_manage_secrets` | Create a write-only secret in `SecretVault` and register `connector_connections` |
| | `PATCH /v1/secrets/{connection_id}` | `can_manage_secrets` | Rotate secret value in place and/or update `name`/`metadata` |
| | `DELETE /v1/secrets/{connection_id}` | `can_manage_secrets` | Delete secret (`409 Conflict` if bound to any agent version) |
| **Specialist Embeds** *(Provisional — High Probability of Revision)* | `POST /v1/embed/sessions` | Public (`embed_key`) | Start a live specialist session (e.g. Tavus Inbound SDR / In-App Support); **`402`** when embed tenant allowance is exhausted |
| | `POST /v1/embed/sessions/{session_id}/complete` | Public (`session_id`) | Poll/complete a session and commit its transcript to the output collection |
| | `POST /v1/webhooks/tavus` | Public (HMAC) | Receive Tavus `application.transcription_ready` webhook |
| **CRM & Reports** | `GET/POST /v1/crm/accounts`, `GET/PATCH /v1/crm/accounts/{context_id}` | CRM accounts `view` / `edit` | Typed projections; RBAC via Accounts collection swimlane |
| | `GET/POST /v1/crm/opportunities`, `GET/PATCH /v1/crm/opportunities/{context_id}` | CRM opportunities `view` / `edit` | Includes `GET /v1/crm/opportunities/{context_id}` detail |
| | `GET/POST /v1/crm/contacts` | CRM contacts `view` / `edit` | |
| | `POST /v1/crm/links`, `GET /v1/crm/revenue-impact` | `edit` / `view` | Entity links + rollups |
| | `POST /v1/crm/salesforce/sync` | Connector Secret | Batch inbound Salesforce sync |
| | `GET /v1/reports/pipeline-forecast`, `…/upcoming-renewals`, `…/revenue-impact`, `…/account-health`, `…/pricing-insights` | Report-specific CRM `view` | See `reports.require_report_permission` |
| **OAuth & Access** | `GET /.well-known/oauth-protected-resource`, `GET /.well-known/oauth-authorization-server` | Public | MCP OAuth discovery |
| | `POST /v1/oauth/register` | Public | Dynamic client registration (`201`) |
| | `GET /v1/oauth/authorize` | Public | `302` → `{PUBLIC_UI_BASE_URL}/?oauth_authorize=1&…` |
| | `GET /v1/oauth/authorize-info`, `POST /v1/oauth/authorize` | Session | Consent metadata + approval (`POST` issues auth code) |
| | `POST /v1/oauth/token` | Public | `authorization_code` + `refresh_token` grants (OAuth error JSON) |
| | `GET/PATCH /v1/access/policies` | Authenticated / Tenant Admin | Tenant `mcp_policy` + `api_policy` ceilings |
| | `GET/DELETE /v1/access/mcp/grants` | Owner / Admin (`?scope=mine|all`) | MCP OAuth grant audit + revoke |
| | `GET/POST/DELETE /v1/access/api-keys` | Owner / Admin (`?scope=mine|all`) | Personal API Keys (`POST` `201`, returns one-time `token`) |
| **MCP (JSON-RPC 2.0)** | `POST /mcp` | Bearer (`mcp`/`pat`) | `initialize`, `ping`, `tools/list`, `tools/call` — see §3.8 |
| | `GET /mcp` | — | `405` (`Allow: POST, DELETE`) |
| | `DELETE /mcp` | — | `204` (stateless; no session teardown) |
| **In-app Chat** | `GET/POST /v1/chat/threads`, `GET/DELETE /v1/chat/threads/{thread_id}` | Session | Per-user threads |
| | `POST /v1/chat/threads/{thread_id}/messages` | Session | SSE (`stream=true`) or JSON (`stream=false`); **`402`** before streaming or persisting when allowance is exhausted |
| | `POST /v1/chat/threads/{thread_id}/confirm-draft` | Session | SME `force` / `cancel` on assistant `ui_cards` |
| **Usage & Billing** | `GET /v1/billing/overview` | Authenticated (read); billing mutations Tenant Admin | Token balance, packs, usage summary (`aiorg_tokens`), ledger, `is_admin` |
| | `PATCH /v1/billing/settings` | Tenant Admin | Auto-reload threshold/pack, `billing_email`, enable/disable auto-reload |
| | `POST /v1/billing/checkout-session` | Tenant Admin | Stripe Hosted Checkout for buy-ahead token pack (`starter_100`, `growth_500`, `scale_2000`, `enterprise_10000`, or `custom` USD) |
| | `POST /v1/billing/setup-session` | Tenant Admin | Stripe Hosted Checkout `mode=setup` to save/replace card on file |
| | `POST /v1/billing/portal-session` | Tenant Admin | Stripe Billing Portal session URL |
| | `POST /v1/billing/auto-reload/trigger` | Tenant Admin | Manually trigger off-session auto-reload invoice (when configured) |
| | `POST /v1/webhooks/stripe` | Public (`Stripe-Signature`) | Idempotent webhook handler for checkout, invoices, and setup intents |
| **Ception Labs Backoffice** | `GET /v1/backoffice/me` | Backoffice staff | Verify staff identity |
| | `GET /v1/backoffice/overview` | Backoffice staff | Platform P&L, usage rollups, per-tenant summary |
| | `GET /v1/backoffice/aws-billing` | Backoffice staff | `Project=aiorg` AWS Cost Explorer + budget insight |
| | `GET /v1/backoffice/rates` | Backoffice staff | List materialized `provider_base_costs` |
| | `PATCH /v1/backoffice/rates/{meter_key}` | Backoffice staff | Edit a unit rate (`reason` required) |
| | `POST /v1/backoffice/rates/sync` | Backoffice staff | On-demand provider rate sync |
| | `GET /v1/backoffice/margins` | Backoffice staff | Global default + per-tenant margin snapshot |
| | `PATCH /v1/backoffice/margins/global` | Backoffice staff | Update `platform_billing_settings.default_margin_pct` (`reason` required) |
| | `PUT /v1/backoffice/tenants/{tenant_id}/margin` | Backoffice staff | Set/clear `tenants.margin_pct` override (`reason` required) |
| | `POST /v1/backoffice/tenants` | Backoffice staff | EA tenant provisioning: Auth0 org + clean starter blueprint + starter token grant + optional admin invite (`reason` required) |
| | `GET /v1/backoffice/signup-settings` | Backoffice staff | `default_starter_tokens`, `allow_self_signup`, `available_blueprints` |
| | `PATCH /v1/backoffice/signup-settings` | Backoffice staff | Update starter credit default and/or self-signup toggle; syncs Auth0 signup policy (`reason` required) |
| | `GET /v1/backoffice/tenants` | Backoffice staff | Cross-tenant list |
| | `GET /v1/backoffice/tenants/{tenant_id}` | Backoffice staff | Tenant drill-down (economics, balance, status, `auth0_org_id`) |
| | `POST /v1/backoffice/tenants/{tenant_id}/adjust-tokens` | Backoffice staff | Manual grant/debit AIOrg Tokens (`reason` required) |
| | `POST /v1/backoffice/tenants/{tenant_id}/flag-deletion` | Backoffice staff | §9.5 flag for deletion (`reason` required) |
| | `POST /v1/backoffice/tenants/{tenant_id}/restore` | Backoffice staff | Restore flagged tenant (`reason` required) |
| | `POST /v1/backoffice/tenants/{tenant_id}/purge` | Backoffice staff | Immediate/scheduled idempotent purge (`reason` required) |
| | `GET /v1/backoffice/audit-log` | Backoffice staff | Append-only `backoffice_audit_log` entries |

Staff routes use `require_backoffice_staff` ([`auth.md`](./auth.md) §5); they are disjoint from customer `/v1/*` session and bearer auth.

---

## 3. Detailed Schemas by Domain

### 3.1 Graph Canvas (`/v1/graph`)

#### `GET /v1/graph`
Returns all non-archived top-level `contexts` (`parent_context_id IS NULL`) and `agents`, plus relational edges derived from active `agent_version_sources` and `agent_version_outputs`.
- **Permission-scoped node payload:** When a caller's `effective_permission` on a node is `minimum`, the node entry returns only canvas card identity (`id`, `node_type`, `kind`, `title`, `department`, `is_enabled`, `effective_permission: "minimum"`, `x`, `y`), omitting internal operational fields (`description`, `subtitle`, `path`, `status`, `handler_ref`, `connector_type`, `schema_ref`, `open_flag_count`).
- **Non-`minimum` context nodes** include canonical `path` (for wizard recommended-path matching and wiring).
- **Non-`minimum` `python_connector` agent nodes** include resolved `connector_type` (for Connection Secrets dropdown filtering in the drawer/wizard).
- **Live agent `status`:** Derived from `is_enabled` and `agent_runs`: `'off'` when `is_enabled = false`; otherwise `'running'` if any run is active, else the latest run's mapped status (`skipped_noop -> skipped`, `blocked_upstream -> blocked`, `pending`/`succeeded`/`failed` as-is), falling back to `config.canvas_status` (coercing stale static `'running'` to `'succeeded'`).

**Response `200 OK`:**
```json
{
  "nodes": [
    {
      "id": "01a25be8-8aa1-7997-a989-a5a469a5484f",
      "node_type": "context",
      "kind": "collection",
      "collection_mode": "append_only",
      "title": "Account & Prospect Conversations",
      "subtitle": "Transcripts of prospect and customer calls",
      "description": "Transcripts of prospect and customer calls",
      "department": "sales",
      "path": "raw/prospect-calls",
      "is_enabled": true,
      "schema_ref": null,
      "open_flag_count": 0,
      "effective_permission": "admin",
      "x": 320.0,
      "y": 140.0
    },
    {
      "id": "01a25be8-8aa2-7903-80d7-ffe79c2bef5e",
      "node_type": "agent",
      "kind": "agent-specialist",
      "slug": "inbound-sdr",
      "title": "Inbound SDR",
      "subtitle": "Qualifies inbound prospects and saves the call",
      "description": "Qualifies inbound prospects and saves the call",
      "department": "sales",
      "is_enabled": true,
      "handler_ref": "specialist.tavus_sdr",
      "status": "succeeded",
      "connector_type": null,
      "open_flag_count": 1,
      "effective_permission": "admin",
      "x": 40.0,
      "y": 140.0
    }
  ],
  "edges": [
    {
      "id": "e-01a25be8-8aa2-7903-80d7-ffe79c2bef5e-01a25be8-8aa1-7997-a989-a5a469a5484f",
      "source": "01a25be8-8aa2-7903-80d7-ffe79c2bef5e",
      "target": "01a25be8-8aa1-7997-a989-a5a469a5484f",
      "animated": true,
      "points": [{ "x": 180.0, "y": 140.0 }]
    }
  ]
}
```

#### `PUT /v1/graph/positions`
```json
{
  "positions": [
    { "node_type": "agent", "node_id": "01a25be8-8aa2-7903-80d7-ffe79c2bef5e", "x": 42.0, "y": 84.0 }
  ]
}
```
**Response `200 OK`:** `{"ok": true, "updated": 1}`

#### `PUT /v1/graph/routes`
```json
{
  "routes": [
    {
      "source": "01a25be8-8aa2-7903-80d7-ffe79c2bef5e",
      "target": "01a25be8-8aa1-7997-a989-a5a469a5484f",
      "points": [{ "x": 180.0, "y": 140.0 }]
    }
  ]
}
```
*(Passing `"points": []` deletes the custom route row and resets the edge to default layout.)*
**Response `200 OK`:** `{"ok": true, "updated": 1}`

---

### 3.2 Agent Nodes (`/v1/agents`, `/v1/agents/{agent_id}`)

#### `POST /v1/agents`
Creates a new agent, connector, or specialist node in the specified `department` swimlane (requires swimlane `admin` permission for `department` or tenant admin), mints its initial `agent_versions` row (`version_num = 1`, optionally materialized from `template_ref`), binds optional initial `inputs` (`agent_version_sources`) and `outputs` (`agent_version_outputs`), sets `agents.active_version_id`, and optionally persists initial `(x, y)` coordinates in `graph_node_positions`.

- **`slug` (optional):** When omitted or blank, the server derives a unique slug from `name` (and tenant collision rules). The Node Creation Wizard omits `slug` and relies on auto-derivation.
- **`connector_type` (optional):** Provider key for `python_connector` nodes (e.g. `salesforce`, `zendesk`). When set (or inferable from `template_ref` / `config`), stored in active `agent_versions.config.connector_type`, combined with default `handler_ref` (`connector.<provider>`), and used by the UI to filter Connection Secrets.
- **Unbound connector guardrail:** When `executor_kind = 'python_connector'` and `connection_id` is `null`, the API **forces** `is_enabled = false` regardless of the request body.
- **Tavus specialist defaults:** When `executor_kind = 'specialist'` with `handler_ref = 'specialist.tavus_sdr'` (explicit or defaulted), merges Tavus preset config from the template/body and creates an `agent_surfaces` embed row when needed so new Tavus nodes open cleanly in the drawer.

```json
{
  "name": "Security Reviewer",
  "slug": "security-reviewer",
  "description": "Audits stories and PRDs against security standards",
  "department": "engineering",
  "executor_kind": "llm",
  "template_ref": null,
  "model": "claude-sonnet-4-6",
  "prompt": "Review each engineering story and PRD for security risks...",
  "allow_internet_access": false,
  "handler_ref": null,
  "connection_id": null,
  "config": {},
  "trigger_mode": "reactive",
  "debounce_seconds": 60,
  "is_enabled": true,
  "inputs": [
    { "source_context_id": "01a25be8-...", "slot_name": "stories", "read_mode": "full_doc", "triggers_run": true }
  ],
  "outputs": [],
  "x": 640.0,
  "y": 420.0
}
```
**Response `201 Created`:** Returns `GET /v1/agents/{agent_id}` payload.

#### `GET /v1/agents/{agent_id}`
Returns the unified 5-tab drawer payload for an agent, connector, or specialist node. Requires `effective_permission >= view`.

**Response `200 OK`:**
```json
{
  "id": "01a25be8-...",
  "node_type": "agent",
  "slug": "competitive-researcher",
  "name": "Competitive Researcher",
  "description": "Compares competitors using docs and strategy",
  "department": "marketing",
  "kind": "agent-llm",
  "executor_kind": "llm",
  "is_enabled": true,
  "effective_permission": "admin",
  "configure": {
    "active_version_id": "01a25ce1-...",
    "version_num": 2,
    "executor_kind": "llm",
    "model": "claude-sonnet-4-6",
    "prompt": "Compare competitors using Product Documentation and Product Strategy...",
    "allow_internet_access": true,
    "template_ref": "competitive-researcher-default",
    "handler_ref": null,
    "connection_id": null,
    "connector_type": null,
    "config": {},
    "trigger_mode": "reactive",
    "debounce_seconds": 60,
    "read_only": false,
    "versions": [
      {
        "id": "01a25ce1-...",
        "version_num": 2,
        "model": "claude-sonnet-4-6",
        "allow_internet_access": true,
        "template_ref": "competitive-researcher-default",
        "created_by": "dev-admin",
        "created_at": "2026-12-12T17:00:00Z"
      }
    ]
  },
  "status": {
    "summary_status": "succeeded",
    "active_nodelet_count": 0,
    "active_session_count": 0,
    "runs": [
      {
        "id": "01a25df0-...",
        "status": "succeeded",
        "trigger_reason": "commit",
        "attempt_count": 1,
        "model": "claude-sonnet-4-6",
        "input_tokens": 1840,
        "output_tokens": 620,
        "cost_usd": "0.014820",
        "status_message": "Updated Competitive Intelligence with Q4 positioning.",
        "error_message": null,
        "langfuse_trace_id": "lf_trace_...",
        "nodelet_count": 1,
        "completed_nodelet_count": 1,
        "started_at": "2026-12-12T16:50:00Z",
        "finished_at": "2026-12-12T16:50:08Z",
        "created_at": "2026-12-12T16:49:00Z"
      }
    ],
    "sessions": []
  },
  "connections": {
    "inputs": [
      {
        "node_id": "01a25be8-...",
        "node_type": "context",
        "kind": "document",
        "title": "Product Documentation",
        "department": "product",
        "slot_name": "docs",
        "read_mode": "full_doc",
        "triggers_run": true
      }
    ],
    "outputs": [
      {
        "node_id": "01a25be8-...",
        "node_type": "context",
        "kind": "document",
        "title": "Competitive Intelligence",
        "department": "marketing",
        "slot_name": "intel"
      }
    ]
  },
  "flags": [
    {
      "id": "01a25f00-...",
      "agent_id": "01a25be8-...",
      "context_id": null,
      "concern": "Competitor pricing section has not been refreshed since Q3 pricing update.",
      "suggested_template_ref": "competitive-researcher-default",
      "author_type": "agent",
      "author_id": "agent-supervisor",
      "addressed": false,
      "addressed_by": null,
      "addressed_at": null,
      "created_at": "2026-12-12T15:00:00Z"
    }
  ],
  "access": {
    "effective_permission": "admin",
    "rules": [
      {
        "group_id": "01a25g00-...",
        "group_slug": "marketing",
        "group_name": "Marketing",
        "swimlane_permission": "edit",
        "node_permission": null,
        "effective_permission": "edit"
      }
    ]
  }
}
```
#### `Agent Supervisor` platform singleton (`slug = agent-supervisor`, `handler_ref = specialist.agent_supervisor`)
`Agent Supervisor` is seeded in the **operations** swimlane with **zero explicit canvas edges** (`source_keys = []` — no `agent_version_sources`, `agent_version_outputs`, or `agent_dependencies` rows). It watches the organization implicitly (see [`agent_runtime.md`](./agent_runtime.md) §4) rather than through graph wiring.

- **`configure.read_only` is `true`** — the System Prompt is platform-managed (Langfuse / code); tenants cannot mint new `agent_versions` or revert configuration.
- **Non-deletable:** `DELETE /v1/agents/{supervisor_id}` returns `400 Bad Request` with `detail`: `Agent Supervisor is a platform-managed singleton and cannot be deleted` (`NodeValidationError`). MCP `mutate_agent(action="delete")` on the supervisor is gated the same way (SME `terrified` assessment).
- **Read-only versions:** `POST /v1/agents/{supervisor_id}/versions` and `POST /v1/agents/{supervisor_id}/versions/{version_id}/revert` return `400` with `detail`: `Agent Supervisor configuration is platform-managed and read-only`.
- **No explicit wiring:** `PUT /v1/agents/{supervisor_id}/connections`, `PUT /v1/contexts/{context_id}/connections` when any listed `input_agent_ids` or `output_agent_ids` is the supervisor, and any agent `outputs[].target_agent_id = supervisor_id` written through `PUT /v1/agents/{agent_id}/connections` / internal `_validate_and_write_agent_wiring`, return `400` with `detail`: `Agent Supervisor watches the entire organization implicitly and cannot be wired to specific nodes`.

#### `PATCH /v1/agents/{agent_id}`
Updates the agent's shared node spine. Updating `is_enabled` requires `effective_permission == admin`; updating `name`, `description`, or `department` requires `effective_permission >= edit`.

Setting `is_enabled: false` also cancels any `pending` or `running` `agent_runs` on the agent (`status = 'skipped_noop'`, `error_message = 'Stopped (node disabled)'`, `finished_at = now()`), and cooperative executor checks prevent stopped runs from committing outputs.

Returns `400 Bad Request` (`NodeValidationError`) when the caller sets `is_enabled: true` on an agent whose active `agent_version` has `executor_kind = 'python_connector'` and `connection_id IS NULL` (connector must bind a Connection Secret before enabling).

```json
{
  "name": "Competitive Researcher",
  "description": "Compares competitors using docs, strategy, and live web search",
  "department": "marketing",
  "is_enabled": true
}
```
**Response `200 OK`:** Returns updated `GET /v1/agents/{agent_id}` payload.

#### `POST /v1/agents/{agent_id}/run`
Enqueues or refreshes an immediate `pending` `agent_run` on the agent's active `agent_version` with `trigger_reason = 'manual'` and `has_direct_change = true`. Supported when the agent is **enabled** and either `executor_kind = 'llm'` **or** the platform **`Agent Supervisor`** (`slug = agent-supervisor` / `handler_ref = specialist.agent_supervisor`). Requires `effective_permission >= edit`. Returns **`402 Payment Required`** when `UsageMeter.check_allowance` fails for the tenant. Returns `400` when the agent is disabled, has no `active_version_id`, or is neither an `llm` executor nor the supervisor.

On succeeded supervisor runs, `GET /v1/agents/{supervisor_id}` → `status.recent_runs[].status_message` falls back to the run's stored audit summary (`agent_runs.error_message` on success — the omniscient JSON `summary`) when `change_summary` is empty, so the drawer **Status** tab shows the latest audit outcome instead of `Completed (no output changes)`. `_run_error_message` still returns `null` for `succeeded` runs.

**Response `202 Accepted`:**
```json
{
  "run_id": "01a25df0-...",
  "agent_id": "01a25be8-...",
  "status": "pending",
  "trigger_reason": "manual"
}
```

#### `POST /v1/agents/{agent_id}/stop`
Cancels any `pending` or `running` `agent_runs` on the agent by setting `status = 'skipped_noop'`, `error_message = 'Stopped by user'`, and `finished_at = now()`. Cooperative checks in the executor abort any in-flight run before or after the LLM call so stopped runs never commit downstream outputs. Requires `effective_permission >= edit`.

**Response `200 OK`:**
```json
{
  "agent_id": "01a25be8-...",
  "stopped_run_ids": ["01a25df0-..."],
  "stopped_count": 1
}
```

#### `DELETE /v1/agents/{agent_id}`
Deletes a custom or starter agent node from the tenant graph. Requires `effective_permission == admin` on the agent. Returns `400 Bad Request` (`NodeValidationError`) when `agent_id` is **`Agent Supervisor`** (`detail`: `Agent Supervisor is a platform-managed singleton and cannot be deleted`).
- If any upstream agent's active version targets `agent_id` in `agent_version_outputs.target_agent_id`, mints a new active `agent_version` on that upstream agent with the edge to `agent_id` removed.
- Nulls `context_versions.agent_version_id` and `context_versions.run_id` references so historical context commits remain intact.
- Deletes `graph_node_positions` and `graph_edge_routes` referencing `agent_id`, deletes the `agents` row (cascading its `agent_versions`, `agent_version_sources`, `agent_version_outputs`, `agent_dependencies`, `node_flags`, and `rbac_node_permissions`), and recomputes `agent_dependencies`.
**Response `200 OK`:** `{"ok": true, "deleted_agent_id": "01a25be8-..."}`

#### `POST /v1/agents/{agent_id}/coedit`
Applies a `template_slug` and/or natural-language `instruction` to produce a **draft** configuration without creating a database row. The user inspects/edits the draft and calls `POST /v1/agents/{agent_id}/versions` to accept it.
```json
{
  "template_slug": "engineering-manager-cursor",
  "instruction": "Emphasize strict unit test verification before opening a PR.",
  "current_prompt": "...",
  "current_model": "claude-sonnet-4-6",
  "current_allow_internet_access": false
}
```
**Response `200 OK`:**
```json
{
  "draft": {
    "model": "claude-sonnet-4-6",
    "prompt": "...",
    "allow_internet_access": false,
    "template_ref": "engineering-manager-cursor",
    "summary": "Applied Engineering Manager → Cursor template and added unit-test gate."
  }
}
```

#### `GET /v1/agents/{agent_id}/versions`
Lists all `agent_versions` for this agent ordered by `version_num DESC`, marking which version is currently active (`is_active`).
```json
{
  "versions": [
    {
      "id": "01a25ce1-...",
      "version_num": 2,
      "is_active": true,
      "executor_kind": "llm",
      "model": "claude-sonnet-4-6",
      "allow_internet_access": true,
      "template_ref": "competitive-researcher-default",
      "handler_ref": null,
      "connection_id": null,
      "trigger_mode": "reactive",
      "debounce_seconds": 60,
      "created_by": "dev-admin",
      "created_at": "2026-12-12T17:00:00Z"
    }
  ]
}
```

#### `POST /v1/agents/{agent_id}/versions`
Mints a new immutable `agent_versions` row, copies `agent_version_sources` and `agent_version_outputs` from the previous active version, sets `agents.active_version_id = new_version_id`, and recomputes `agent_dependencies`. Returns `400 Bad Request` (`NodeValidationError`) for **`Agent Supervisor`** (`detail`: `Agent Supervisor configuration is platform-managed and read-only`).
```json
{
  "model": "claude-sonnet-4-6",
  "prompt": "Updated system instructions...",
  "allow_internet_access": true,
  "template_ref": "competitive-researcher-default",
  "connection_id": null,
  "config": {},
  "trigger_mode": "reactive",
  "debounce_seconds": 60
}
```
**Response `201 Created`:**
```json
{
  "agent_id": "01a25be8-...",
  "agent_version_id": "01a25ce9-...",
  "version_num": 3
}
```

#### `GET /v1/agents/{agent_id}/versions/{version_id}`
Returns the complete historical snapshot of a specific `agent_version`, including its `prompt`, `model`, `config`, and the exact `inputs` (`agent_version_sources`) and `outputs` (`agent_version_outputs`) bound to that version.
```json
{
  "id": "01a25ce1-...",
  "agent_id": "01a25be8-...",
  "version_num": 2,
  "is_active": true,
  "executor_kind": "llm",
  "model": "claude-sonnet-4-6",
  "prompt": "Compare competitors using Product Documentation and Product Strategy...",
  "allow_internet_access": true,
  "template_ref": "competitive-researcher-default",
  "handler_ref": null,
  "connection_id": null,
  "config": {},
  "trigger_mode": "reactive",
  "debounce_seconds": 60,
  "created_by": "dev-admin",
  "created_at": "2026-12-12T17:00:00Z",
  "connections": {
    "inputs": [
      {
        "node_id": "01a25be8-...",
        "node_type": "context",
        "kind": "document",
        "title": "Product Documentation",
        "department": "product",
        "slot_name": "docs",
        "read_mode": "full_doc",
        "triggers_run": true
      }
    ],
    "outputs": [
      {
        "node_id": "01a25be8-...",
        "node_type": "context",
        "kind": "document",
        "title": "Competitive Intelligence",
        "department": "marketing",
        "slot_name": "intel"
      }
    ]
  }
}
```

#### `POST /v1/agents/{agent_id}/versions/{version_id}/revert`
Rolls the agent back to `version_id` by minting a new `agent_version` (`version_num = max + 1`) that clones `version_id`'s configuration, `agent_version_sources`, and `agent_version_outputs`, activating it as `active_version_id`, and validating `agent_dependencies` acyclicity. Returns `400 Bad Request` (`NodeValidationError`) for **`Agent Supervisor`** (`detail`: `Agent Supervisor configuration is platform-managed and read-only`).
**Response `201 Created`:**
```json
{
  "agent_id": "01a25be8-...",
  "agent_version_id": "01a25cf2-...",
  "reverted_to_version_id": "01a25ce1-...",
  "version_num": 4
}
```

#### `GET /v1/agents/{agent_id}/connections` / `PUT /v1/agents/{agent_id}/connections`
`GET` returns the active version's `inputs` (`agent_version_sources`) and `outputs` (`agent_version_outputs`).
`PUT` rewires an agent's upstream context inputs and downstream context/agent outputs by **minting and activating a new `agent_version`** (preserving prior versions' wiring history) and validating:
1. **`Agent Supervisor` guardrail:** Returns `400 Bad Request` (`NodeValidationError`) when `agent_id` is the supervisor, or when any `outputs[].target_agent_id` names the supervisor (`detail`: `Agent Supervisor watches the entire organization implicitly and cannot be wired to specific nodes`).
2. `read_mode` is `'full_doc'` or `'retrieval'`.
3. `guidance` contexts cannot be in `outputs` (`400 Bad Request`).
4. `document` contexts cannot have a second distinct writer agent (`409 Conflict`).
5. `agent_dependencies` remains acyclic (`400 Bad Request` on cycle).

```json
{
  "inputs": [
    {
      "source_context_id": "01a25be8-...",
      "slot_name": "docs",
      "read_mode": "full_doc",
      "triggers_run": true
    }
  ],
  "outputs": [
    {
      "target_context_id": "01a25be8-...",
      "target_agent_id": null,
      "slot_name": "intel"
    }
  ]
}
```
**Response `200 OK`:** Returns updated `connections` block plus new `active_version_id` and `version_num`.

#### `GET /v1/agents/{agent_id}/access`
Returns the caller's `effective_permission` on this agent plus the per-group RBAC resolution matrix (`swimlane_permission` from `rbac_swimlane_permissions` for the agent's `department`, explicit `node_permission` from `rbac_node_permissions` where `agent_id = agent.id`, and the resulting `effective_permission` per group). Requires `effective_permission >= view`.
```json
{
  "agent_id": "01a25be8-...",
  "department": "marketing",
  "effective_permission": "admin",
  "rules": [
    {
      "group_id": "01a25g00-...",
      "group_slug": "marketing",
      "group_name": "Marketing",
      "swimlane_permission": "edit",
      "node_permission": null,
      "effective_permission": "edit"
    }
  ]
}
```

#### `PUT /v1/agents/{agent_id}/access`
Replaces node-level RBAC overrides (`rbac_node_permissions`) for this agent. Requires `effective_permission == admin`. Passing `permission_level: null` removes the node override for that group so it inherits the department swimlane permission.
```json
{
  "overrides": [
    { "group_id": "01a25g00-...", "permission_level": "view" }
  ]
}
```
**Response `200 OK`:** Returns updated `GET /v1/agents/{agent_id}/access` payload.

---

### 3.3 Context Nodes (`/v1/contexts`, `/v1/contexts/{context_id}`)

#### `POST /v1/contexts`
Creates a new top-level context node (`node_kind`: `document`, `collection`, or `guidance`; `parent_context_id = null`) in the specified `department` swimlane (requires swimlane `admin` permission for `department` or tenant admin):
- When `node_kind = 'collection'`, requires `collection_mode` (`'append_only'` or `'keyed'`).
- When `node_kind` is `'document'` or `'guidance'`, commits initial `context_versions` row (`version_num = 1`) from `properties` + `markdown` and sets `current_version_id`.
- **`path` (optional):** When omitted or blank, the server derives a unique path from `department` + `title`. The Node Creation Wizard omits `path` and relies on auto-derivation.
- **`template_ref` (optional):** Must reference a `node_templates` row with `target_type = 'context'`; seeds `node_kind`, `collection_mode`, `schema_ref`, `properties`, and `markdown` from template defaults (body fields override template defaults).
- Optionally persists initial `(x, y)` coordinates in `graph_node_positions`.
```json
{
  "title": "Security Standards",
  "path": "engineering/security-standards",
  "template_ref": null,
  "description": "Mandatory application and infrastructure security controls",
  "department": "engineering",
  "node_kind": "guidance",
  "collection_mode": null,
  "schema_ref": null,
  "index_for_retrieval": false,
  "is_enabled": true,
  "properties": {
    "owner": "security"
  },
  "markdown": "# Security Standards\n\nAll external secrets must live in Connection Secrets...",
  "x": 520.0,
  "y": 420.0
}
```
**Response `201 Created`:** Returns `GET /v1/contexts/{context_id}` payload.

#### `GET /v1/contexts/{context_id}`
Returns the unified 5-tab drawer and full-screen expand payload for any context (`document`, `guidance`, `collection`, or collection child item). Requires `effective_permission >= view`.

**Response `200 OK`:**
```json
{
  "id": "01a25be8-...",
  "node_type": "context",
  "parent_context_id": null,
  "node_kind": "document",
  "collection_mode": null,
  "path": "sales/sdr-enablement",
  "title": "SDR Enablement",
  "description": "Talking points the inbound SDR uses on calls",
  "department": "sales",
  "is_enabled": true,
  "index_for_retrieval": false,
  "schema_ref": null,
  "effective_permission": "admin",
  "configure": {
    "properties": {
      "kind": "enablement",
      "owner": "sales-enablement"
    },
    "markdown": "# SDR Enablement\n\n...",
    "current_version_id": "01a25be9-...",
    "version_num": 1,
    "versions": [
      {
        "id": "01a25be9-...",
        "version_num": 1,
        "actor_type": "human",
        "actor_id": "seed",
        "change_summary": "Initial mocked SDR enablement context",
        "reviewed_at": null,
        "created_at": "2026-12-12T00:00:00Z"
      }
    ],
    "children": []
  },
  "status": {
    "last_updated_at": "2026-12-12T00:00:00Z",
    "version_count": 1,
    "child_count": 0,
    "unreviewed_count": 0,
    "recent_activity": [
      {
        "version_id": "01a25be9-...",
        "context_id": "01a25be8-...",
        "title": "SDR Enablement",
        "version_num": 1,
        "actor_type": "human",
        "actor_id": "seed",
        "change_summary": "Initial mocked SDR enablement context",
        "created_at": "2026-12-12T00:00:00Z"
      }
    ]
  },
  "connections": {
    "inputs": [
      {
        "node_id": "01a25be8-...",
        "node_type": "agent",
        "kind": "agent-llm",
        "title": "SDR Enablement",
        "department": "sales",
        "slot_name": "enablement"
      }
    ],
    "outputs": [
      {
        "node_id": "01a25be8-...",
        "node_type": "agent",
        "kind": "agent-specialist",
        "title": "Inbound SDR",
        "department": "sales",
        "slot_name": "enablement_context",
        "read_mode": "full_doc",
        "triggers_run": false
      }
    ]
  },
  "flags": [],
  "access": {
    "effective_permission": "admin",
    "rules": []
  }
}
```
*(Note on context connections directionality:*
- *`connections.inputs` = **upstream agents that write to this context** (`agent_version_outputs.target_context_id = context.id`). Always `[]` for `guidance` contexts.*
- *`connections.outputs` = **downstream agents that read from this context** (`agent_version_sources.source_context_id = context.id`).)*

#### `PATCH /v1/contexts/{context_id}`
Updates spine metadata (`title`, `description`, `department`, `is_enabled`) and/or commits a new `context_versions` snapshot when `properties` or `markdown` is supplied (using `commit.commit_document` so `blobs`, `context_versions`, and reactive downstream `agent_runs` waves are updated atomically).
```json
{
  "title": "SDR Enablement",
  "description": "Talking points the inbound SDR uses on calls",
  "is_enabled": true,
  "properties": {
    "kind": "enablement",
    "owner": "sales-enablement"
  },
  "markdown": "# SDR Enablement\n\nUpdated objection responses...",
  "change_summary": "Updated pricing objection section"
}
```
**Response `200 OK`:** Returns updated `GET /v1/contexts/{context_id}` payload.

#### `DELETE /v1/contexts/{context_id}`
Removes a context node (or collection child item) from the active graph. Requires `effective_permission == admin` on the context.
- For any agent whose active version reads from `context_id` (`agent_version_sources`) or writes to `context_id` (`agent_version_outputs`), mints and activates a new `agent_version` with `context_id` removed from its wiring and recomputes `agent_dependencies`.
- Sets `is_archived = true` and `is_enabled = false` on `context_id` (and on any child contexts where `parent_context_id = context_id`) so historical `context_versions` and `version_sources` causal lineage remain intact, and deletes `graph_node_positions` and `graph_edge_routes` referencing `context_id`.
**Response `200 OK`:** `{"ok": true, "deleted_context_id": "01a25be8-..."}`

#### `GET /v1/contexts/{context_id}/versions`
Lists all `context_versions` for a `document`, `guidance`, or collection child context ordered by `version_num DESC`, marking which version is `is_current`.
```json
{
  "versions": [
    {
      "id": "01a25be9-...",
      "version_num": 2,
      "is_current": true,
      "parent_version_id": "01a25be8-...",
      "reverted_to_version_id": null,
      "blob_sha256": "e3b0c442...",
      "actor_type": "human",
      "actor_id": "dev-admin",
      "agent_version_id": null,
      "run_id": null,
      "change_summary": "Updated pricing objection section",
      "reviewed_at": null,
      "reviewed_by": null,
      "created_at": "2026-12-12T17:10:00Z"
    }
  ]
}
```

#### `POST /v1/contexts/{context_id}/versions`
Commits a new `context_version` (`properties` + `markdown` + `change_summary`) on a `document`, `guidance`, or `keyed` collection child context (`409 Conflict` on `append_only` collection child contexts after version 1).
```json
{
  "properties": {
    "kind": "enablement",
    "owner": "sales-enablement"
  },
  "markdown": "# SDR Enablement\n\nUpdated objection responses...",
  "change_summary": "Updated pricing objection section"
}
```
**Response `201 Created`:**
```json
{
  "context_id": "01a25be8-...",
  "context_version_id": "01a25bf0-...",
  "version_num": 3
}
```

#### `GET /v1/contexts/{context_id}/versions/{version_id}`
Reads the full snapshot of a specific historical `context_version` (decompressing its S3/blob payload via `blob_sha256`), including its structured `properties`, `markdown` body, causal upstream `sources` (`version_sources`), and `citations` (`version_citations`).
```json
{
  "id": "01a25be9-...",
  "context_id": "01a25be8-...",
  "version_num": 1,
  "is_current": false,
  "parent_version_id": null,
  "reverted_to_version_id": null,
  "actor_type": "human",
  "actor_id": "seed",
  "agent_version_id": null,
  "run_id": null,
  "change_summary": "Initial mocked SDR enablement context",
  "reviewed_at": null,
  "reviewed_by": null,
  "created_at": "2026-12-12T00:00:00Z",
  "properties": {
    "kind": "enablement"
  },
  "markdown": "# SDR Enablement\n\n...",
  "sources": [
    {
      "source_version_id": "01a25aa0-...",
      "context_id": "01a25a90-...",
      "path": "product/docs",
      "title": "Product Documentation",
      "version_num": 1
    }
  ],
  "citations": []
}
```

#### `POST /v1/contexts/{context_id}/versions/{version_id}/revert`
Reverts the context to historical snapshot `version_id` by appending a new head `context_version` (`version_num = max + 1`, `parent_version_id = current_version_id`, `reverted_to_version_id = version_id`, `blob_sha256 = target.blob_sha256`) and triggering downstream reactive wave propagation.
**Response `201 Created`:**
```json
{
  "context_id": "01a25be8-...",
  "context_version_id": "01a25bf5-...",
  "reverted_to_version_id": "01a25be9-...",
  "version_num": 4
}
```

#### `GET /v1/contexts/{context_id}/connections` / `PUT /v1/contexts/{context_id}/connections`
`GET` returns upstream agents that write to this context (`inputs`) and downstream agents that read from this context (`outputs`).
`PUT` updates which agents write to this context (`inputs`) and which agents read from this context (`outputs`). For every agent whose active wiring changes, mints and activates a new `agent_version` inside the same transaction and validates `guidance` zero-writer (`400`), `document` single-writer (`409`), and DAG acyclicity (`400`). Returns `400 Bad Request` (`NodeValidationError`) when `input_agent_ids` or `output_agent_ids` includes **`Agent Supervisor`** (`detail`: `Agent Supervisor watches the entire organization implicitly and cannot be wired to specific nodes`).
```json
{
  "input_agent_ids": ["01a25be8-..."],
  "output_agent_ids": ["01a25be8-..."]
}
```
**Response `200 OK`:** Returns updated `connections` block.

#### `GET /v1/contexts/{context_id}/access`
Returns the caller's `effective_permission` on this context plus the per-group RBAC resolution matrix (`swimlane_permission`, `node_permission` where `context_id = context.id`, and `effective_permission` per group). Requires `effective_permission >= view`.
```json
{
  "context_id": "01a25be8-...",
  "department": "sales",
  "effective_permission": "admin",
  "rules": [
    {
      "group_id": "01a25g00-...",
      "group_slug": "sales",
      "group_name": "Sales",
      "swimlane_permission": "edit",
      "node_permission": null,
      "effective_permission": "edit"
    }
  ]
}
```

#### `PUT /v1/contexts/{context_id}/access`
Replaces node-level RBAC overrides (`rbac_node_permissions`) for this context. Requires `effective_permission == admin`. Passing `permission_level: null` removes the node override for that group so it inherits the department swimlane permission.
**Response `200 OK`:** Returns updated `GET /v1/contexts/{context_id}/access` payload.

#### `GET /v1/contexts/{context_id}/children`
Lists child `contexts` (`parent_context_id = context_id`) inside a `collection`, including each child's `id`, `path`, `title`, `description`, `metadata` (`properties`), `current_version_id`, and `updated_at`.

#### `POST /v1/contexts/{context_id}/children`
Creates (for `append_only` collections) or upserts by `key`/`path` (for `keyed` collections) a child `context` inside collection `context_id` and commits its versioned `properties + markdown` body.
```json
{
  "key": "prd-enterprise-rbac",
  "title": "Enterprise Swimlane & Node RBAC",
  "properties": {
    "status": "draft",
    "priority": "P0",
    "owner": "pm"
  },
  "markdown": "# Enterprise Swimlane & Node RBAC\n\n## Problem\n...",
  "change_summary": "Created initial PRD draft"
}
```
**Response `201 Created`:** Returns `GET /v1/contexts/{child_id}` payload.

---

### 3.4 Templates, Models & Red Flags

#### `GET /v1/templates`
Lists global `node_templates` rows used by the Node Creation Wizard and `template_ref` materialization.

**Query parameters (all optional):**
- `target_type` — `agent` | `context`
- `executor_kind` — `llm` | `python_connector` | `specialist` (meaningful when `target_type = agent`)
- `context_node_kind` — `document` | `collection` | `guidance` (meaningful when `target_type = context`)
- `target_connector_type` — provider key (e.g. `salesforce`, `zendesk`, `gong`, `cursor`)
- `direction` — `pull` | `push` (connector and paired-agent templates)

**Response `200 OK`:**
```json
{
  "templates": [
    {
      "slug": "engineering-manager-cursor",
      "name": "Engineering Manager → Cursor",
      "description": "Dispatches stories to Cursor background agents with verification gates",
      "target_type": "agent",
      "executor_kind": "llm",
      "context_node_kind": null,
      "target_connector_type": "cursor",
      "direction": "push",
      "handler_ref": null,
      "default_model": "claude-sonnet-4-6",
      "default_prompt": "...",
      "default_allow_internet_access": false,
      "default_config": {},
      "default_collection_mode": null,
      "default_schema_ref": null,
      "default_markdown": null,
      "default_properties": {},
      "recommended_input_paths": ["engineering/stories"],
      "recommended_output_paths": []
    },
    {
      "slug": "product-strategy",
      "name": "Product Strategy",
      "description": "Human-owned product direction guidance",
      "target_type": "context",
      "executor_kind": null,
      "context_node_kind": "guidance",
      "target_connector_type": null,
      "direction": null,
      "handler_ref": null,
      "default_model": null,
      "default_prompt": null,
      "default_allow_internet_access": false,
      "default_config": {},
      "default_collection_mode": null,
      "default_schema_ref": null,
      "default_markdown": "# Product Strategy\n\n...",
      "default_properties": {},
      "recommended_input_paths": [],
      "recommended_output_paths": []
    }
  ]
}
```

#### `GET /v1/models`
Returns the platform-curated model catalog from the active `LlmProvider.list_models()` for the deployment's `LLM_BACKEND` (and, when `LLM_BACKEND=direct`, whichever vendor API keys are configured). The canonical set is four models: `claude-sonnet-4-6`, `claude-opus-4-6`, `gemini-2.5-pro`, `gemini-2.5-flash`.

```json
{
  "models": [
    { "id": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6", "provider": "anthropic" },
    { "id": "claude-opus-4-6", "label": "Claude Opus 4.6", "provider": "anthropic" },
    { "id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro", "provider": "google" },
    { "id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash", "provider": "google" }
  ]
}
```

#### `POST /v1/seed/dogfood`
Dev-only (rejects `APP_ENV=prod` with **`403`**). Idempotently creates or updates the `dogfood` tenant starter graph. When header `X-Tenant-Slug` is present and not `dogfood`, returns **`403`** (`dogfood seed is only allowed for the dogfood tenant`). Optional request body:

```json
{ "reset": true }
```

When `reset` is `true`, clears and re-seeds dogfood data (including reactive starter `llm` agents and recomputed `agent_dependencies`) before applying the standard idempotent seed pass. On normal refreshes (`reset` omitted or `false`), existing `is_enabled` toggles, cleared document content, and sample CRM/issue records are preserved so UI reloads do not clobber operator dogfood state.

**Response `200 OK`:** Seed summary payload (tenant id/slug and created/updated counts).

---

#### `GET /v1/flags`
Query parameters: `addressed` (`true` | `false`, optional), `agent_id` (optional), `context_id` (optional).
Returns all matching `node_flags` joined with target node `title`, `node_type`, `kind`, and `department`, plus a live **`supervisor`** object for the tenant's `Agent Supervisor` (used by the left-nav **Red Flags** header). When the supervisor is not seeded, `supervisor` is `null`.

**Response `200 OK`:**
```json
{
  "flags": [
    {
      "id": "01a25f00-...",
      "agent_id": null,
      "context_id": "01a25be8-...",
      "concern": "[Churn Risk] Acme threatened cancellation on latest prospect call.",
      "suggested_template_ref": null,
      "author_type": "agent",
      "author_id": "agent-supervisor",
      "addressed": false,
      "addressed_by": null,
      "addressed_at": null,
      "created_at": "2026-12-12T15:00:00Z",
      "node_title": "Account & Prospect Conversations",
      "node_type": "context",
      "kind": "collection",
      "department": "sales"
    }
  ],
  "supervisor": {
    "id": "01a25b10-...",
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
      "id": "01a25df0-...",
      "status": "succeeded",
      "trigger_reason": "manual",
      "summary": "Audited recent calls, meetings, CRM, and guidance; raised 1 red flag.",
      "input_tokens": 420,
      "output_tokens": 110,
      "cost_usd": "0.002910",
      "started_at": "2026-12-12T17:00:00Z",
      "finished_at": "2026-12-12T17:00:12Z",
      "created_at": "2026-12-12T17:00:00Z"
    },
    "usage": {
      "run_count": 1,
      "input_tokens": 420,
      "output_tokens": 110,
      "total_tokens": 530,
      "total_cost_usd": "0.002910"
    }
  }
}
```

- **`supervisor.status`:** Same live derivation as graph card status (`off` when disabled; otherwise `running` when any supervisor run is active, else latest run status mapped like `GET /v1/graph`).
- **`supervisor.open_flag_count` / `addressed_flag_count`:** Tenant-wide `node_flags` totals (all authors), not supervisor-authored-only.
- **`supervisor.latest_run.summary`:** Mirrors the succeeded run's audit text (`agent_runs.error_message` on success).
- **`supervisor.usage`:** Cumulative `usage_events` for the tenant where `agent_id = supervisor_id` **or** `metadata->>'category' = 'supervision'` (supervision LLM metering from Tier B runs).

#### `POST /v1/flags`
Requires `effective_permission >= edit` on the target node. Exactly one of `agent_id` or `context_id` must be non-null.
```json
{
  "agent_id": "01a25be8-...",
  "context_id": null,
  "concern": "Prompt does not reference the new Pricing & Packaging guidance doc.",
  "suggested_template_ref": null
}
```
**Response `201 Created`:** Returns the created flag object.

#### `PATCH /v1/flags/{flag_id}`
Requires `effective_permission >= edit` on the flag's target node.
```json
{
  "addressed": true
}
```
**Response `200 OK`:** Returns updated flag with `addressed_by = auth.actor_id` and `addressed_at = now()`.

---

### 3.5 Auth, Onboarding & Dev Personas (`/v1/auth/*`, `/v1/onboarding/*`)

#### `GET /v1/auth/config` (public)
**Response `200 OK`:**
```json
{
  "auth_mode": "dev_bypass",
  "auth0_domain": "",
  "auth0_client_id": "",
  "auth0_audience": "https://api.aiorg.ceptionlabs.ai",
  "allow_self_signup": false,
  "default_starter_tokens": 1000000.0,
  "available_blueprints": [{ "slug": "b2b_saas_default", "name": "B2B SaaS Default", "description": "…" }]
}
```

#### `GET /v1/auth/me`
Requires session auth via `get_me_context` (tenant-scoped JWT **or** org-less onboarding principal).

When the caller has no resolved tenant (`OnboardingPrincipal`), returns `tenant_id: null`, empty groups/permissions, `needs_onboarding: true`, and `is_admin: false`.

When tenant-scoped, merges `AuthContext` with `GET /v1/rbac/me` swimlane permissions and sets `needs_onboarding: false`.

#### `GET /v1/auth/dev-personas`
Available only when `auth_mode() == "dev_bypass"`; otherwise **`404`**.

**Response `200 OK`:** `{ "active_tenant_slug", "tenants": [{ "id", "slug", "name", "token_balance" }], "personas": [{ "id", "label", "user_id", "email", "group_slug", "role" }], "groups": [{ "id", "slug", "name", "is_tenant_admin", "can_manage_secrets" }] }`.

#### `POST /v1/onboarding/tenant`
Authenticated via `get_onboarding_principal` (valid session without requiring `org_id`). **`403`** when `get_public_signup_settings().allow_self_signup` is `false`.

**Request body:**
```json
{
  "name": "Acme Corp",
  "slug": "acme",
  "blueprint_slug": "b2b_saas_default"
}
```

**Response `201 Created`:** `{ "tenant_id", "id", "slug", "name", "status": "active", "auth0_org_id", "token_balance", "blueprint_slug" }` after Auth0 Organization creation, `create_self_serve_tenant`, `materialize_starter_graph`, `grant_tenant_starter_tokens` for `default_starter_tokens`, and `tenant_users` upsert for the caller.

---

### 3.6 Users & Access (`/v1/rbac/*`)

#### `GET /v1/rbac/me`
```json
{
  "actor_id": "dev-admin",
  "tenant_id": "01a25be8-...",
  "tenant_slug": "dogfood",
  "is_admin": true,
  "can_manage_secrets": true,
  "groups": [
    {
      "id": "01a25g00-...",
      "slug": "admins",
      "name": "Admins",
      "is_tenant_admin": true,
      "can_manage_secrets": true
    }
  ],
  "swimlane_permissions": {
    "sales": "admin",
    "marketing": "admin",
    "product": "admin",
    "engineering": "admin",
    "cx": "admin",
    "operations": "admin"
  }
}
```

#### `GET /v1/rbac/users`
**Response `200 OK`:** `{ "users": [{ "user_id", "email", "display_name", "status", "groups": [{ "id", "slug", "name", "is_tenant_admin" }], "first_seen_at", "last_seen_at" }] }`.

#### `DELETE /v1/rbac/users/{user_id}`
Tenant admin only. **`400`** when removing the last tenant administrator. **Response `200 OK`:** `{ "ok": true, "removed_user_id", "revoked_oauth_grants", "revoked_api_keys" }`.

#### `GET /v1/rbac/invitations`
**Response `200 OK`:** `{ "invitations": [{ "id", "email", "group_ids", "groups", "auth0_invitation_id", "invite_url", "invited_by", "status", "expires_at", "accepted_by_user_id", "accepted_at", "created_at" }] }`.

#### `POST /v1/rbac/invitations`
Tenant admin only. Body: `{ "email": string, "group_ids"?: uuid[] }` (defaults to `admins` when omitted). **`201 Created`** returns the invitation object; **`400`** if a pending invite already exists for the email.

#### `DELETE /v1/rbac/invitations/{invitation_id}`
Tenant admin only. Marks invitation `revoked` and revokes Auth0 Organization invitation when present.

#### `GET /v1/rbac/sso-connections`
**Response `200 OK`:** `{ "connections": [{ "id", "name", "display_name", "strategy", "auth0_connection_id", "status", "domains", "show_as_button", "assign_membership_on_login", "ticket_url", "ticket_expires_at", "metadata", "created_by", "created_at", "updated_at" }] }`.

#### `POST /v1/rbac/sso-connections`
Tenant admin only. Body requires `display_name`, `strategy` (`oidc` | `samlp` | `waad` | `google-apps` | `okta`), `domains` (non-empty list); optional `name`, `show_as_button`, `assign_membership_on_login`, `options` (OIDC/SAML direct config). **`201 Created`** returns stored connection (may include `ticket_url` for self-service setup).

#### `PATCH /v1/rbac/sso-connections/{connection_id}` / `DELETE /v1/rbac/sso-connections/{connection_id}`
Tenant admin only. PATCH accepts partial display name, domains, button/membership flags, and `status`.

#### `GET /v1/rbac/groups`
Lists all `rbac_groups` for the tenant, including `is_tenant_admin`, `can_manage_secrets`, `members` (`user_id` list), `swimlane_permissions` (`department -> permission_level`), and `node_override_count`.

#### `POST /v1/rbac/groups` / `PATCH /v1/rbac/groups/{group_id}` / `DELETE /v1/rbac/groups/{group_id}`
Tenant-admin CRUD for custom groups (`is_tenant_admin`, `can_manage_secrets`), group members (`rbac_group_members`), IdP claim mapping (`idp_group_name`), and department swimlane defaults (`rbac_swimlane_permissions`). Last-admin lockout → **`400`** when an admin group would be left empty.

---

### 3.7 Connection Secrets (`/v1/secrets*`)

#### `GET /v1/secrets` (Permission-Scoped Payload; optional `?connector_type=`)
Lists `connector_connections` in the tenant (optionally filtered by `?connector_type=salesforce`). Raw secret values are write-only and never returned.
- **When caller has `can_manage_secrets` (or `is_admin`):** Returns the full management payload including `masked_hint`, `metadata`, `used_by`, `created_at`, and `updated_at`.
```json
{
  "secrets": [
    {
      "id": "01a25be8-...",
      "name": "Prod Salesforce",
      "connector_type": "salesforce",
      "masked_hint": "••••9f2a",
      "metadata": { "instance_url": "https://acme.my.salesforce.com" },
      "used_by": [
        { "agent_id": "01a25be8-...", "slug": "salesforce-pull", "name": "Salesforce Pull" }
      ],
      "created_at": "2026-12-12T00:00:00Z",
      "updated_at": "2026-12-12T00:00:00Z"
    }
  ]
}
```
- **When caller is a standard user without `can_manage_secrets`:** Returns a smaller, non-sensitive projection (`id`, `name`, `connector_type`) so users with `view`/`edit` permission on a Connector node can bind an existing secret from the dropdown without seeing `masked_hint`, `metadata`, or cross-graph `used_by` inventory:
```json
{
  "secrets": [
    {
      "id": "01a25be8-...",
      "name": "Prod Salesforce",
      "connector_type": "salesforce"
    }
  ]
}
```

#### `POST /v1/secrets` (`can_manage_secrets` required)
Encrypts `secret_value` in `SecretVault` (`secret_vault_entries` locally or AWS Secrets Manager in prod), computes `masked_hint`, and inserts `connector_connections`.
```json
{
  "name": "Prod Zendesk",
  "connector_type": "zendesk",
  "secret_value": "zd_api_token_...",
  "metadata": { "subdomain": "acme" }
}
```
**Response `201 Created`:** Returns the created secret summary (with `masked_hint`, never `secret_value`).

#### `PATCH /v1/secrets/{connection_id}` (`can_manage_secrets` required)
Rotates `secret_value` in place (updating `masked_hint` and `updated_at` without breaking bound connectors) and/or updates `name`/`metadata`.

#### `DELETE /v1/secrets/{connection_id}` (`can_manage_secrets` required)
Deletes the connection and its vault entry. Returns `409 Conflict` if any agent version references `connection_id`.

---

### 3.8 Specialist Embeds & Webhooks (`/v1/embed/*`, `/v1/webhooks/*`) *(Provisional — High Probability of Revision)*

> **Note:** The current embed/webhook contract is shaped around external WebRTC rooms (`specialist.tavus_sdr`). Expect this surface to be revised as non-Tavus interactive specialists (e.g. in-app text chat, voice-only interviewers) are introduced — specifically to accept caller/visitor context on session start (`account_domain`, `user_email`, `page_url`), support turn-by-turn message exchange (`POST /v1/embed/sessions/{session_id}/messages`), and generalize provider webhooks to `/v1/webhooks/{provider}`.

---

### 3.9 OAuth, Access Policies & MCP (`/.well-known/*`, `/v1/oauth/*`, `/v1/access/*`, `POST /mcp`)

Environment bases: `PUBLIC_API_BASE_URL` (default `http://localhost:8888`), `PUBLIC_UI_BASE_URL` (default `http://localhost:3000`).

#### Discovery

**`GET /.well-known/oauth-protected-resource`** — `200`
```json
{
  "resource": "http://localhost:8888/mcp",
  "authorization_servers": ["http://localhost:8888"],
  "scopes_supported": ["read_only", "read_write"],
  "bearer_methods_supported": ["header"]
}
```

**`GET /.well-known/oauth-authorization-server`** — `200` with `issuer`, `authorization_endpoint` (`/v1/oauth/authorize`), `token_endpoint`, `registration_endpoint`, `response_types_supported: ["code"]`, `grant_types_supported: ["authorization_code", "refresh_token"]`, `code_challenge_methods_supported: ["S256"]`, `token_endpoint_auth_methods_supported: ["none"]`.

#### OAuth client & token exchange

**`POST /v1/oauth/register`** — body `{ "client_name": string, "redirect_uris": string[] }`. **`201`** `{ client_id, client_name, redirect_uris, token_endpoint_auth_method, grant_types, response_types, created_at }`. **`400`** validation errors.

**`GET /v1/oauth/authorize`** — query `client_id`, `redirect_uri`, `response_type=code`, `code_challenge`, `code_challenge_method=S256`, `scope` (`read_only|read_write`), optional `state`. **`302`** to UI consent URL with mirrored query params.

**`GET /v1/oauth/authorize-info`** — session auth; query `client_id`, optional `redirect_uri`. **`200`** `{ client_id, client_name, redirect_uris, mcp_policy, actor_id, tenant_slug, is_admin, allowed_scopes[] }`. **`404`** unknown client; **`400`** redirect mismatch.

**`POST /v1/oauth/authorize`** — session auth; body:
```json
{
  "client_id": "mcp_client_…",
  "redirect_uri": "cursor://…",
  "code_challenge": "…",
  "code_challenge_method": "S256",
  "scope": "read_write",
  "state": "optional",
  "approved": true
}
```
If `approved: false` → **`200`** `{ approved: false, redirect_url }` with `error=access_denied`. If approved → **`200`** `{ approved: true, code, scope, redirect_url, expires_in: 300 }`. **`400`** / **`403`** on policy or validation failures.

**`POST /v1/oauth/token`** — `application/json` or `application/x-www-form-urlencoded`. OAuth error envelope `{ error, detail?, error_description? }` with appropriate status.

| `grant_type` | Required fields | Success `200` |
|---|---|---|
| `authorization_code` | `code`, `client_id`, `redirect_uri`, `code_verifier` | `{ access_token, token_type: "Bearer", expires_in: 3600, refresh_token, scope, grant_id }` |
| `refresh_token` | `refresh_token`; optional `client_id` | Same shape (rotates both tokens) |

#### Tenant access policies & tokens

**`GET /v1/access/policies`** — **`200`** `{ mcp_policy, api_policy, is_admin }`.

**`PATCH /v1/access/policies`** — body `{ mcp_policy?, api_policy? }` (`disabled|read_only|read_write`). Tenant admin only. **`200`** updated policies. **`403`** non-admin.

**`GET /v1/access/mcp/grants?scope=mine|all`** — **`200`** `{ grants: [...], mcp_policy }`. `scope=all` requires tenant admin. Grant objects include `id`, `client_id`, `client_name`, `user_id`, `group_slugs`, `scope`, `masked_hint`, `last_used_at`, `expires_at`, `revoked_at`, `created_at`, `is_active`.

**`DELETE /v1/access/mcp/grants/{grant_id}`** — owner or admin. **`200`** updated grant; **`404`** / **`403`**.

**`GET /v1/access/api-keys?scope=mine|all`** — **`200`** `{ api_keys: [...], api_policy }`.

**`POST /v1/access/api-keys`** — body `{ name, scope?: "read_only", expires_in_days?: number }`. **`201`** key row plus one-time `token` field. **`403`** when `api_policy=disabled`.

**`DELETE /v1/access/api-keys/{key_id}`** — same ownership rules as grants.

#### `POST /mcp` — Streamable HTTP JSON-RPC 2.0

Single JSON object per request. Authenticated `Bearer` required unless returning **`401`** JSON `{ error: "unauthorized", detail }` + `WWW-Authenticate` header.

| Method | Result |
|---|---|
| `initialize` | `protocolVersion: "2025-03-26"`, `capabilities.tools.listChanged: false`, `serverInfo: { name: "aiorg-mcp", version: "0.1.0" }` |
| `notifications/initialized` | **`202`** empty body when `id` omitted; else empty result |
| `ping` | `{}` |
| `tools/list` | `{ tools: [{ name, description, inputSchema }] }` — omits `mode=write` tools when `token_scope=read_only` |
| `tools/call` | Params `{ name, arguments? }`. Success wraps tool JSON in `content: [{ type: "text", text }]`, `structuredContent`, `isError: false`. Domain failures (`LookupError`/`ValueError`) return `isError: true` with structured `{ error }`. Unknown tool → JSON-RPC `-32601`. Permission → HTTP **`403`** JSON-RPC `-32003`. Parse errors → **`-32700`** with HTTP `400` where applicable. |

**12-tool catalog** (`aiorg/mcp_tools.py`):

| Name | Mode |
|---|---|
| `get_org_graph` | read |
| `search_contexts` | read |
| `get_context` | read |
| `get_agent` | read |
| `query_crm` | read |
| `get_report` | read |
| `mutate_context` | write |
| `mutate_agent` | write |
| `mutate_crm` | write |
| `manage_flags` | write |
| `manage_access` | write |
| `manage_secrets` | write |

**SME assessment** (`mutate_context`, `mutate_agent`): when anti-practice heuristics yield `assessment` of `worried` or `terrified` and `arguments.force` is not `true`, the tool returns (without mutating):
```json
{
  "applied": false,
  "force_required": true,
  "assessment": "worried",
  "advice": "…",
  "matched_templates": [],
  "draft": { "tool": "mutate_agent", "arguments": { } }
}
```
Levels rank `neutral < good < solid < worried < terrified`. Successful applies return `applied: true` with `result` and echo `assessment` / `advice` / `matched_templates`.

---

### 3.10 In-app Chat (`/v1/chat/*`)

Session-authenticated; threads are private per `auth.actor_id` within the tenant.

#### Thread CRUD

**`GET /v1/chat/threads?limit=50`** — `limit` 1–100. **`200`** `{ threads: [...] }` with saturation fields `saturation_pct`, `recommend_new_chat`.

**`POST /v1/chat/threads`** — **`201`** body optional `{ title?, model?, parent_thread_id? }`.

**`GET /v1/chat/threads/{thread_id}`** — **`200`** thread + `messages[]`. **`404`** if not owned.

**`DELETE /v1/chat/threads/{thread_id}`** — **`200`** `{ deleted: true, id }`.

#### `POST /v1/chat/threads/{thread_id}/messages`

Checks tenant **AIOrg Token** allowance immediately after the thread is resolved for the caller (preserving **`404`** on unknown or other-user threads) and before `StreamingResponse` or inserting into `chat_messages`. Returns **`402 Payment Required`** when allowance is exhausted for both `stream=true` and `stream=false`.

Body:
```json
{
  "message": "…",
  "model": null,
  "stream": true,
  "ui_context": { "active_view": "map", "selected_node_id": null },
  "referenced_thread_ids": [],
  "deterministic": false,
  "simulate_saturation": false
}
```

Optional header `X-Chat-Deterministic: 1` (non-prod only) forces `LocalDeterministicProvider`.

**Streaming (`stream: true`, default):** `Content-Type: text/event-stream`; each line `data: <json>\n\n`. Event `type` values:

| `type` | Payload |
|---|---|
| `thinking_delta` | `{ text }` |
| `tool_call_start` | tool metadata |
| `tool_call_result` | tool output summary |
| `ui_card` | `{ card }` interactive assistant card |
| `text_delta` | `{ text }` |
| `ui_effects` | `{ effects }` cache-invalidation hints for UI |
| `usage_snapshot` | `{ usage }` turn metering |
| `done` | `{ message, thread }` persisted assistant row |
| `error` | `{ detail }` terminal failure |

**Non-streaming (`stream: false`):** **`200`** `{ message, thread, events, ui_effects, usage }`.

#### `POST /v1/chat/threads/{thread_id}/confirm-draft`

Body `{ message_id, card_id, decision: "force" | "cancel" }`. **`200`** applies or dismisses an SME-blocked draft card from the assistant message. **`400`** / **`403`** / **`404`** on invalid card or ownership.

---

### 3.11 CRM opportunity detail (`GET /v1/crm/opportunities/{context_id}`)

**`GET /v1/crm/opportunities/{context_id}`** — requires CRM opportunities collection `view`. **`200`** opportunity detail projection from `crm.get_opportunity_detail`. **`403`** insufficient RBAC; **`404`** not found.

---

### 3.12 Customer Usage & Billing (`/v1/billing/*`, `/v1/webhooks/stripe`)

Session-authenticated tenant routes (same `get_auth_context` as other `/v1/*` except webhook). Balances and usage are denominated in **AIOrg Tokens** (`10,000 AIOrg Tokens = $1.00`); Stripe pack checkout and invoice records include USD cash amounts.

| Route | Auth | Notes |
|---|---|---|
| `GET /v1/billing/overview` | Any authenticated user in tenant | `billing` (`token_balance`, `monthly_token_budget`, saved `payment_method`, `auto_reload_enabled`, `auto_reload_threshold_tokens`, `auto_reload_pack_id`), `packs` (`catalog`, `custom_limits`), `usage_summary` (burn in `aiorg_tokens` by source, department, node, daily), `ledger`, `is_admin` |
| `PATCH /v1/billing/settings` | Tenant Admin | `auto_reload_enabled`, `auto_reload_threshold_tokens`, `auto_reload_pack_id`, `billing_email`, `clear_billing_email`, `monthly_token_budget`, `clear_monthly_token_budget` |
| `POST /v1/billing/checkout-session` | Tenant Admin | Body `{ "pack_id": "growth_500" }` or `{ "pack_id": "custom", "custom_amount_usd": number }` ($25–$100,000) → `{ "session_id": "...", "url": "<stripe_checkout_url>", "pack": ... }` |
| `POST /v1/billing/setup-session` | Tenant Admin | Optional JSON body (`success_url`, `cancel_url`); save/replace default payment method via Hosted Checkout `setup` |
| `POST /v1/billing/portal-session` | Tenant Admin | Optional JSON body (`return_url`); Stripe Customer Portal URL |
| `POST /v1/billing/auto-reload/trigger` | Tenant Admin | Off-session invoice when auto-reload is enabled and a card is on file |
| `POST /v1/webhooks/stripe` | `Stripe-Signature` | Processes `checkout.session.completed`, `invoice.paid`, `invoice.payment_failed`, `setup_intent.succeeded`; credits `billing_ledger_entries` idempotently |

Mutating billing routes return **`403`** for non–tenant-admin callers. Pack IDs: `starter_100` ($100 / 1M tokens), `growth_500` ($500 / 5.25M, +5%), `scale_2000` ($2,000 / 22M, +10%), `enterprise_10000` ($10,000 / 115M, +15%), `custom` (tier-matched bonus).

---

### 3.13 Ception Labs Backoffice (`/v1/backoffice/*`)

Isolated staff control plane ([`auth.md`](./auth.md) §5). Cross-tenant reads and writes execute through dedicated `SECURITY DEFINER` Postgres functions. Every mutating route requires a non-empty JSON **`reason`** string, appends to `backoffice_audit_log` (before/after JSON), and emits a structured event to **`aiorg-prod-security-audit`**.

| Route | Purpose |
|---|---|
| `GET /v1/backoffice/me` | Staff identity (`email`, `display_name`, `role`) |
| `GET /v1/backoffice/overview?days=` | Platform KPIs: prepaid cash, token liability, earned consumption, COGS by resource, gross profit/margin %, per-tenant rollup |
| `GET /v1/backoffice/aws-billing?days=` | Top-down `Project=aiorg` AWS Cost Explorer spend and `$50` monthly budget summary |
| `GET /v1/backoffice/rates` | Materialized `provider_base_costs` rows |
| `PATCH /v1/backoffice/rates/{meter_key}` | Update `raw_unit_cost_usd` (`reason` required) |
| `POST /v1/backoffice/rates/sync` | On-demand catalog sync into `provider_base_costs` |
| `GET /v1/backoffice/margins` | `platform_billing_settings.default_margin_pct` and per-tenant overrides |
| `PATCH /v1/backoffice/margins/global` | Set global default margin % (`reason` required; default **30%**) |
| `PUT /v1/backoffice/tenants/{tenant_id}/margin` | Set or clear `tenants.margin_pct` (`reason` required) |
| `GET /v1/backoffice/tenants` | Cross-tenant index |
| `GET /v1/backoffice/tenants/{tenant_id}` | Drill-down: balance, margin, Stripe metadata, lifecycle status, usage economics |
| `POST /v1/backoffice/tenants/{tenant_id}/adjust-tokens` | Manual grant/debit (`delta_tokens`, `reason`) |
| `POST /v1/backoffice/tenants/{tenant_id}/flag-deletion` | `status = flagged_for_deletion`, schedule purge (default +30 days), block traffic (`reason`) |
| `POST /v1/backoffice/tenants/{tenant_id}/restore` | Restore flagged tenant (`reason`) |
| `POST /v1/backoffice/tenants/{tenant_id}/purge` | Idempotent immediate purge (`reason`) |
| `GET /v1/backoffice/audit-log?limit=` | Append-only staff audit log |

#### `POST /v1/backoffice/tenants`
Body: `{ "name", "slug", "initial_tokens"?: number, "admin_email"?: string, "blueprint_slug"?: "b2b_saas_default", "reason" }` (non-empty `reason`). Defaults `initial_tokens` from `default_starter_tokens`. **`201 Created`:** `{ "tenant_id", "id", "slug", "name", "status": "active", "auth0_org_id", "token_balance", "blueprint_slug", "initial_invitation"?: { "invitation_id", "email", "invite_url" } }`.

#### `GET /v1/backoffice/signup-settings` / `PATCH /v1/backoffice/signup-settings`
GET returns `{ "default_starter_tokens", "allow_self_signup", "available_blueprints", "updated_by", "updated_at" }`. PATCH body: `{ "default_starter_tokens"?: number, "allow_self_signup"?: boolean, "reason" }` (at least one setting + `reason`). When `allow_self_signup` changes, syncs Auth0 database signup policy via Management API.

