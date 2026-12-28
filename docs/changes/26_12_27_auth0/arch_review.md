# Architecture Review — `26_12_27_auth0`

**Reviewed:** 2026-12-27 · **Plan version:** 11 steps across 5 phases (Steps 1A, 1B, 1C, 2A, 2B, 3A, 3B, 3C, 4A, 4B, 5A, 5B — 12 step units total)

## Verdict

The plan's overall architecture — `PyJWT[crypto]` (`PyJWKClient`) RS256 verification mirroring `backoffice_auth.py`, `tenants.auth0_org_id` 1:1 Organization resolution via `SECURITY DEFINER` helpers, `httpx`-based Auth0 Management API client with deterministic offline fallback, stdlib `scripts/setup_auth0.py` modeled on `scripts/setup_stripe_sandbox.py`, declarative `b2b_saas_default.json` starter blueprints, and `@auth0/auth0-react` + `dev_bypass` switchers in both SPAs — fits the existing codebase well. All four **Blockers** (**F1** SQL column/function/route mismatches against migrations `010`–`012`, **F2** `AuthContext` attribute names and pre-tenant onboarding auth isolation, **F3** `rbac_groups.idp_group_name` null/empty-string handling in `nodes.py`, and **F6** standard Auth0 SDK, namespaced Post-Login Action claims, `initiate_login_uri` invitation handoff, and Management API sync on `allow_self_signup` / `POST /v1/onboarding/tenant`) and two **Should-fix** items (**F4** starter `seed_grant` credit ordering and `backoffice.record_audit_event` deduplication, and **F5** SPA query/RBAC state invalidation on persona/tenant switch + backward-compatible `actor_id` in `secrets.py`) have been applied.

## What already exists

- **`services/api/code/aiorg/backoffice_auth.py:56-135` (`_auth0_jwks_client`, `_verify_backoffice_jwt`):** Existing `PyJWKClient` + `jwt.decode(..., algorithms=["RS256"])` pattern. Reuse the same JWKS caching and error handling in `services/api/code/aiorg/auth.py` (`Auth0IdentityProvider`).
- **`services/api/code/aiorg/auth.py:16-27,251-342` (`AuthContext`, `_resolve_aiorg_bearer`, `get_auth_context`):** Existing frozen `AuthContext` (`tenant_id`, `actor_id`, `tenant_slug`, `mode`, `group_ids`, `group_slugs`, `is_admin`, `can_manage_secrets`, `token_scope`, `auth_channel`) and `aiorg_mcp_` / `aiorg_pat_` bearer resolution. Extend `AuthContext` additively with `email` and `display_name` while preserving all existing field names.
- **`services/api/code/aiorg/nodes.py:810-1075` (`get_rbac_me`, `list_rbac_groups`, `create_rbac_group`, `patch_rbac_group`, `delete_rbac_group`):** Existing `/v1/rbac/me` and `/v1/rbac/groups` domain functions and routes (`services/api/code/handlers/nodes.py:226-280`). Reuse `get_rbac_me` for `/v1/auth/me` and extend `nodes.py` in-place for last-admin lockout guards, `/v1/rbac/users`, `/v1/rbac/invitations`, and `/v1/rbac/sso-connections`.
- **`services/api/code/aiorg/backoffice.py:118-161,643-726` (`record_audit_event`, `purge_tenant`) & `services/db/migrations/012_backoffice_functions.sql`:** Existing `record_audit_event` helper (which already writes to `backoffice_insert_audit_log` and `logging.getLogger("aiorg.security_audit")`) and `backoffice_mark_tenant_purged(p_tenant_id uuid)`. Reuse `record_audit_event` for new Backoffice mutations and extend `backoffice_mark_tenant_purged`, `backoffice_list_tenants`, and `backoffice_get_tenant_detail` in `013_auth0_and_tenant_onboarding.sql`.
- **`services/api/code/aiorg/seed.py:270,655,1463,3099,3737-3795` (`_ensure_node_templates`, `crm.ensure_crm_collections`, `_ensure_crm_collection_canvas_metadata`, `recompute_agent_dependencies`, `_ensure_rbac_group`, `_ensure_swimlane_permissions`):** Existing idempotent graph-building primitives to call from `services/api/code/aiorg/blueprints/__init__.py:materialize_starter_graph`.
- **`scripts/setup_stripe_sandbox.py`:** Existing stdlib-only (`urllib.request`, `json`, `os`, `sys`) idempotent provider bootstrap script pattern to mirror in `scripts/setup_auth0.py`.

## Findings

### F1 — Plan references non-existent SQL columns, token prefixes, and Backoffice purge function/route names · Blocker
**Where:** Step 1A, Step 2A, Step 2B, Step 3A, Step 3B, Step 3C / `plan.md:25,97,137,194,229` & `approach.md:48,63,87,132`
**Quote:**
- `plan.md:194` — *"Revokes all active `mcp_oauth_grants` (`set revoked_at = now() where tenant_id = %s and user_id = %s and revoked_at is null`) and `api_keys` (`set revoked_at = now() where tenant_id = %s and created_by = %s and revoked_at is null`) for that user in the tenant."*
- `approach.md:48` — *"`platform_billing_settings` extension (`singleton = true`)"*
- `plan.md:25` & `plan.md:229` — *"Update `backoffice_get_tenant_detail(p_tenant_id uuid)` and `backoffice_purge_tenant(p_tenant_id uuid, p_confirm_slug text, p_staff_email text, p_reason text)`"* / *"`DELETE /v1/backoffice/tenants/{id}` (`purge_tenant`)"*
- `plan.md:97,137` & `approach.md:87` — *"PAT (`aiorg_pat_*`) and MCP OAuth (`aiorg_oat_*`) bearer tokens ... handled in `resolve_auth()`"*
**What the plan does:**
1. Queries `api_keys.created_by` when revoking a removed user's Personal API Keys.
2. Refers to `platform_billing_settings.singleton = true` instead of `id = true`.
3. Refers to a non-existent SQL function `backoffice_purge_tenant(uuid, text, text, text)` and HTTP `DELETE /v1/backoffice/tenants/{id}` instead of the actual `backoffice_mark_tenant_purged(p_tenant_id uuid)` in `012_backoffice_functions.sql:579` and `POST /v1/backoffice/tenants/{tenant_id}/purge` in `handlers/backoffice.py:264`.
4. Refers to MCP OAuth tokens as `aiorg_oat_*` and `resolve_auth()` instead of `aiorg_mcp_` (`MCP_TOKEN_PREFIX` in `access_tokens.py:25`) and `get_auth_context` / `_resolve_aiorg_bearer` (`auth.py:251,314`).
**Why it's a problem:**
- `api_keys` (`010_mcp_api_access_and_chat.sql:114-127`) has column `user_id text not null` (no `created_by` column); running `where tenant_id = %s and created_by = %s` raises `psycopg.errors.UndefinedColumn`.
- `platform_billing_settings` (`011_usage_and_billing.sql:46-52`) has primary key `id boolean primary key default true check (id)` (no `singleton` column); querying `where singleton = true` raises `psycopg.errors.UndefinedColumn`.
- `backoffice.purge_tenant()` (`services/api/code/aiorg/backoffice.py:703`) calls `select backoffice_mark_tenant_purged(%s)`. If `013_auth0_and_tenant_onboarding.sql` defines a separate `backoffice_purge_tenant` function instead of replacing `backoffice_mark_tenant_purged(p_tenant_id uuid)` (and updating `backoffice_list_tenants()` + `backoffice_get_tenant_detail(p_tenant_id uuid)`), `POST /v1/backoffice/tenants/{tenant_id}/purge` will not delete `tenant_users`, `tenant_invitations`, or `tenant_sso_connections` and will not clear `tenants.auth0_org_id`.
**Well-trodden alternative:**
1. Use `where tenant_id = %s and user_id = %s and revoked_at is null` on both `mcp_oauth_grants` and `api_keys`, and also prevent `_resolve_aiorg_bearer` (`auth.py:277`) from granting access when a user row in `tenant_users` has `status = 'suspended'`.
2. Use `where id = true` in all `platform_billing_settings` queries/updates.
3. In `013_auth0_and_tenant_onboarding.sql`, update `backoffice_list_tenants()`, `backoffice_get_tenant_detail(p_tenant_id uuid)`, and `backoffice_mark_tenant_purged(p_tenant_id uuid)` (adding `delete from tenant_sso_connections`, `delete from tenant_invitations`, `delete from tenant_users`, and clearing `auth0_org_id = null` on the tombstoned `tenants` row), and test `POST /v1/backoffice/tenants/{tenant_id}/purge`.
4. Use `aiorg_mcp_` and `get_auth_context` / `_resolve_aiorg_bearer` consistently in `plan.md`, `approach.md`, and `testing_plan.md`.
**Precedent:** `services/db/migrations/010_mcp_api_access_and_chat.sql:114-127`, `011_usage_and_billing.sql:46-52`, `012_backoffice_functions.sql:39,92,579`, `services/api/code/handlers/backoffice.py:264`.
**Cost of changing:** Zero extra files; updates SQL/code specifications in Steps 1A, 2A, 2B, 3A, 3B, 3C.
**Status:** ✅ applied

### F2 — `AuthContext` attribute names drift from the codebase (`is_admin` vs `is_tenant_admin`) and pre-tenant onboarding (`POST /v1/onboarding/tenant`) lacks a dedicated auth dependency · Blocker
**Where:** Step 2A & Step 3B / `plan.md:91,101,107,110,184-187` & `approach.md:83,91,96,100,123-126` / `services/api/code/aiorg/auth.py:16-38,314-342`
**Quote:**
- `plan.md:107,110` — *"Compute effective `groups`, `is_tenant_admin`, and `department_permissions` via `resolve_actor_permissions` and return `AuthContext`."* / *"`GET /v1/auth/me` (authenticated): returns `actor_id`, `email`, `display_name`, `tenant_id`, `tenant_slug`, `is_tenant_admin`, `groups`, `department_permissions`, `auth_mode`."*
- `plan.md:101` — *"Resolve tenant via `resolve_tenant_by_auth0_org_id(org_id)` (allowing pre-tenant `POST /v1/onboarding/tenant` or `GET /v1/auth/me` when `org_id` is absent only as needed, and otherwise rejecting missing/unknown `org_id` with `403 Forbidden`)"*
**What the plan does:**
1. Refers to `auth.is_tenant_admin`, `auth.groups`, and `auth.department_permissions` on `AuthContext` and a non-existent `resolve_actor_permissions` helper.
2. Expects `Auth0IdentityProvider.resolve()` (whose signature in `auth.py:30-37` does not receive `request: Request`) to conditionally allow missing `org_id` on `POST /v1/onboarding/tenant` and `GET /v1/auth/me` while rejecting missing `org_id` on all other routes.
**Why it's a problem:**
- `AuthContext` (`services/api/code/aiorg/auth.py:16-27`) defines `is_admin: bool`, `can_manage_secrets: bool`, `group_ids: tuple[UUID, ...]`, and `group_slugs: tuple[str, ...]`. Every existing module (`nodes.py`, `access_tokens.py`, `billing.py`, `secrets.py`, `mcp_tools.py`) reads `auth.is_admin` and `auth.group_slugs`. Changing or assuming `auth.is_tenant_admin` / `auth.groups` raises `AttributeError`.
- If `get_auth_context` allows an Auth0 JWT with no `org_id` to return a sentinel `AuthContext`, any tenant-scoped route using `Depends(get_auth_context)` could be reached without a valid tenant instead of failing closed with `403 Forbidden`.
**Well-trodden alternative:**
1. Keep all existing `AuthContext` fields intact (`tenant_id`, `actor_id`, `tenant_slug`, `mode`, `group_ids`, `group_slugs`, `is_admin`, `can_manage_secrets`, `token_scope`, `auth_channel`) and add `email: str | None = None` and `display_name: str | None = None` (plus a `@property def is_tenant_admin(self) -> bool: return self.is_admin` convenience alias). In `nodes.py:get_rbac_me` (`GET /v1/rbac/me`) and `handlers/auth.py` (`GET /v1/auth/me`), return both `is_admin` and `is_tenant_admin`, `group_slugs` and `groups`, and `swimlane_permissions` and `department_permissions` (computed via existing `nodes.resolve_swimlane_permissions(conn, auth=auth)`).
2. Keep `get_auth_context` strictly tenant-scoped (always requiring a valid active tenant and rejecting missing/unknown `org_id` with `403 Forbidden` + `emit_security_audit("auth.tenant_unresolved", outcome="denied", ...)`). Provide a dedicated FastAPI dependency `get_onboarding_principal` (and `get_me_context`) in `services/api/code/aiorg/auth.py` used only by `POST /v1/onboarding/tenant` and `GET /v1/auth/me` that verifies the RS256 JWT (or `dev_bypass` headers) even when `org_id` is absent on the token.
**Precedent:** `services/api/code/aiorg/auth.py:16-27,314-342` and `services/api/code/aiorg/nodes.py:810-843` (`get_rbac_me`).
**Cost of changing:** Zero extra files; clarifies `auth.py`, `handlers/auth.py`, and `nodes.py` in Steps 2A and 3B.
**Status:** ✅ applied

### F3 — `create_rbac_group` and `patch_rbac_group` in `nodes.py` store empty-string `""` for `idp_group_name` and cannot clear `idp_group_name` to `NULL`, which would wipe group members during SSO group sync · Blocker
**Where:** Step 2A, Step 3B, Step 4A / `plan.md:106,257` & `services/api/code/aiorg/nodes.py:924,1004-1008`
**Quote:**
- `plan.md:106` — *"When an IdP `groups` claim list is present on the token, reconcile `rbac_group_members` for `rbac_groups` where `idp_group_name is not null`: insert membership for groups whose `idp_group_name` is in the claim list, and remove membership from `idp_group_name is not null` groups not in the claim list (never touching groups where `idp_group_name is null`)."*
- `services/api/code/aiorg/nodes.py:1004-1008` —
  ```python
  for field in ("name", "description", "idp_group_name"):
      if field in body and body[field] is not None:
          updates.append(f"{field} = %s")
          params.append(body[field])
  ```
**What the plan does:** Adds an `idp_group_name` input to `NewGroupDialog` and `GroupCard` in `users-access-view.tsx` and reconciles `rbac_groups` where `idp_group_name is not null` in `Auth0IdentityProvider.resolve()`, without fixing how `create_rbac_group` and `patch_rbac_group` in `nodes.py` handle empty strings or `None` for `idp_group_name`.
**Why it's a problem:**
1. When the UI submits an empty text input `idp_group_name: ""` on group create or save, `nodes.py:924` and `1005` store `""` (empty string) in `rbac_groups.idp_group_name`. In Postgres, `'' IS NOT NULL` is `TRUE`. On the next SSO login with a `groups` claim, `Auth0IdentityProvider` treats every such group as IdP-mapped to `""` and removes the user from it.
2. When an admin clears an existing `idp_group_name` (`{"idp_group_name": null}`), `patch_rbac_group` (`nodes.py:1005`) ignores `None` because of `if field in body and body[field] is not None:`, making it impossible to unbind an IdP group claim once set.
**Well-trodden alternative:**
1. In `services/api/code/aiorg/nodes.py` (`create_rbac_group` and `patch_rbac_group`), normalize `idp_group_name = (str(raw).strip() or None) if raw is not None else None`, and when `"idp_group_name" in body` on `PATCH`, update `idp_group_name = %s` even when the normalized value is `None` (`NULL`).
2. In `Auth0IdentityProvider.resolve()`, filter IdP-mapped groups with `nullif(trim(idp_group_name), '') is not null`.
**Precedent:** `services/db/migrations/011_usage_and_billing.sql:429` (explicit nullable field clearing on patch) and `services/api/code/aiorg/nodes.py:924,1005`.
**Cost of changing:** Zero extra files; handled in `services/api/code/aiorg/nodes.py` and `services/api/code/aiorg/auth.py` in Steps 2A and 3B.
**Status:** ✅ applied

### F4 — Starter token credit (`seed_grant`) should be applied once after `materialize_starter_graph` wipes bootstrap usage, and Backoffice audit logging should use `backoffice.record_audit_event` rather than duplicating inserts in SQL · Should-fix
**Where:** Step 1A, Step 3A, Step 3B / `plan.md:22-24,155,166-167,186` & `services/api/code/aiorg/backoffice.py:118-161`
**Quote:** `plan.md:166-167` — *"Calls `backoffice_create_tenant(...)` to create the tenant row + `seed_grant` ledger entry + `backoffice_audit_log` entry. Under `db.connect(tenant_id=tenant_id)`, runs `materialize_starter_graph(...)`, restores `tenants.token_balance = initial_tokens` and the single `seed_grant` ledger row..."*
**What the plan does:**
1. Inserts the `seed_grant` row in `backoffice_create_tenant` (and `create_self_serve_tenant`), then wipes `billing_ledger_entries` inside `materialize_starter_graph` (because `commit.commit_document` records `document_commit` and `document_kilobytes` usage debits when seeding starter guidance/documents), and then re-inserts the `seed_grant` row and resets `tenants.token_balance` a second time.
2. Has `backoffice_update_signup_settings` and `backoffice_create_tenant` insert directly into `backoffice_audit_log` inside SQL while `services/api/code/aiorg/backoffice.py` already has `record_audit_event(conn, *, staff, action, reason, target_tenant_id, resource_id, before_state, after_state)` (`backoffice.py:118-161`) which calls `backoffice_insert_audit_log` and emits to `aiorg.security_audit`.
**Why it's a problem:**
- Inserting `seed_grant`, deleting it during `materialize_starter_graph`, and re-inserting it under `app_user` is redundant and fragile.
- Writing to `backoffice_audit_log` in both the SQL function and `backoffice.record_audit_event` either creates duplicate rows in `backoffice_audit_log` or omits `before_state`, `after_state`, `ip_address`, and `request_id` on the SQL-inserted row.
**Well-trodden alternative:**
1. Have `backoffice_create_tenant` and `create_self_serve_tenant` insert the `tenants` row with `token_balance = 0`. Run `materialize_starter_graph` (which reuses `seed.py` helpers `_ensure_node_templates`, `crm.ensure_crm_collections`, `_ensure_crm_collection_canvas_metadata`, `recompute_agent_dependencies`, `_ensure_rbac_group`, `_ensure_swimlane_permissions` and wipes bootstrap `usage_events`, `billing_ledger_entries`, and `agent_runs`). Then call a `SECURITY DEFINER` helper `grant_tenant_starter_tokens(p_tenant_id, p_amount_tokens, p_ledger_entry_id, p_actor_id, p_description)` once to set `tenants.token_balance = p_amount_tokens` and insert the single `'seed_grant'` row in `billing_ledger_entries` when `p_amount_tokens > 0`.
2. Record Backoffice mutations (`signup_settings.update`, `tenant.create`) through `backoffice.record_audit_event(...)` (and `emit_security_audit`), matching every other function in `services/api/code/aiorg/backoffice.py`.
**Precedent:** `services/api/code/aiorg/seed.py:1499-1520` (`_reset_dogfood_billing_grant`) and `services/api/code/aiorg/backoffice.py:118-161,445,550,589,631,716`.
**Cost of changing:** Zero extra files; simplifies `013_auth0_and_tenant_onboarding.sql`, `aiorg/blueprints/__init__.py`, `aiorg/backoffice.py`, and `aiorg/nodes.py` in Steps 1A, 3A, and 3B.
**Status:** ✅ applied

### F5 — Switching persona or tenant in `services/ui` must refresh `App.tsx` RBAC state and TanStack Query caches, and `secrets.py` audit instrumentation must keep `actor_id` optional · Should-fix
**Where:** Step 2A & Step 4A / `plan.md:93,114,245,253` / `services/ui/code/src/App.tsx:98-115` & `services/api/code/aiorg/secrets.py:368,417,475`
**Quote:**
- `plan.md:114` — *"`services/api/code/aiorg/secrets.py` (`secrets.created`, `secrets.updated`, `secrets.deleted`, `secrets.attached`)"*
- `plan.md:307,315` — *"Open the Header User/Dev Switcher (`data-testid="user-dev-switcher"`), switch persona to `alice@dogfood.local (Sales)`, and verify non-admin access restrictions take effect in `Users & Access`"* / *"use the Header User/Dev Switcher to switch the active tenant to `e2e-acme-<suffix>`."*
**What the plan does:**
1. Wires `emit_security_audit` into `services/api/code/aiorg/secrets.py` (`create_secret`, `update_secret`, `delete_secret`), which are called directly by `services/api/code/tests/test_secrets.py` without an `auth` or `actor_id` parameter, and lists `secrets.attached` under `secrets.py` even though connector secret binding (`connection_id`) happens in `services/api/code/aiorg/nodes.py` (`create_agent`, `patch_agent`, `create_agent_version`).
2. Adds a Header User/Dev Switcher in `services/ui`, while `services/ui/code/src/App.tsx:98-115` only fetches `/v1/rbac/me` once on initial mount (`useEffect(..., [])`) and `services/ui/code/src/components/graph/org-graph.tsx:405` caches the graph under `queryKey: ['graph']`. Also, in `DevBypassIdentityProvider.resolve()`, `plan.md:93` defaults `email` to `f"{actor_id}@{slug}.local"`, which produces `"alice@dogfood.local@dogfood.local"` when `actor_id` is already an email persona like `"alice@dogfood.local"`.
**Why it's a problem:**
- Requiring `actor_id` in `secrets.create_secret` / `update_secret` / `delete_secret` breaks `pytest services/api/code/tests/test_secrets.py` (Step 2A test criterion).
- Without re-fetching `/v1/rbac/me` and invalidating TanStack Query caches (`queryClient.invalidateQueries()`) on persona/tenant change in `AuthProvider`, `App.tsx`'s `isAdmin` / `canManageSecrets` and `OrgGraph`'s `['graph']` query remain stale after switching persona or tenant in Step 5A.
**Well-trodden alternative:**
1. Keep `actor_id: str | None = None` optional on `create_secret`, `update_secret`, and `delete_secret` in `secrets.py` (passing `actor_id=auth.actor_id` from `handlers/secrets.py` and `mcp_tools.py`), and emit `secrets.attached` in `nodes.py` when `connection_id` is bound/changed on an agent.
2. In `DevBypassIdentityProvider.resolve()`, default `email` to `actor_id if "@" in actor_id else f"{actor_id}@{resolved_slug}.local"`.
3. In `services/ui/code/src/lib/auth.tsx` and `services/ui/code/src/App.tsx`, trigger `queryClient.invalidateQueries()` and refresh `/v1/rbac/me` + `/v1/auth/me` (closing any open node drawer on tenant change) whenever the active persona or tenant changes.
**Precedent:** `services/ui/code/src/App.tsx:98-167` and `services/api/code/handlers/secrets.py:76-129`.
**Cost of changing:** Adds `services/api/code/handlers/secrets.py` (modify) to Step 2A and `touch_list`; handled in `auth.py`, `secrets.py`, `handlers/secrets.py`, `nodes.py`, `src/lib/auth.tsx`, and `src/App.tsx`.
**Status:** ✅ applied

### F6 — Standard Auth0 compliance: `@auth0/auth0-react` SDK, namespaced Post-Login Action claims, `initiate_login_uri` + `?invitation` forwarding, and Auth0 Management API sync on `allow_self_signup` / `POST /v1/onboarding/tenant` · Blocker
**Where:** Step 1B, Step 3A, Step 3B, Step 4A, Step 4B / `plan.md:45-61,163-164,185-189,245-256,282-289` & `approach.md:18,35-42,74-82,113-114,124-126,154-166,182-186`
**What the plan did:**
1. Proposed hand-rolling OAuth 2.0 Authorization Code + PKCE via Web Crypto (`crypto.subtle`) in `services/ui` and `services/backoffice` instead of using the official `@auth0/auth0-react` SDK (`^2.32.0`, which supports React 19).
2. Configured the Post-Login Action `aiorg-enrich-token-claims` in `scripts/setup_auth0.py` to set un-namespaced OIDC claim names (`email`, `email_verified`, `name`) via `api.accessToken.setCustomClaim`, which Auth0 rejects as restricted claim names on access tokens.
3. Omitted `initiate_login_uri` on the Customer SPA client in `scripts/setup_auth0.py` (required by Auth0's `POST /api/v2/organizations/{id}/invitations` API) and omitted forwarding `?invitation=<ticket>&organization=<org_id>` query parameters to `loginWithRedirect({ authorizationParams: { invitation, organization } })` in the SPA.
4. Omitted calling `auth0_mgmt` when toggling `allow_self_signup` in `PATCH /v1/backoffice/signup-settings` (to toggle `options.disable_signup` on `Username-Password-Authentication` and `organization_usage = "allow"` vs. `"require"` on the Customer SPA client per `prd.md` §2 & §4.4) and omitted calling `auth0_mgmt.add_organization_members` (`POST /api/v2/organizations/{id}/members`) in `POST /v1/onboarding/tenant` so the creator can obtain an `org_id`-scoped token for their new Organization.
**Well-trodden alternative:**
1. Use `@auth0/auth0-react` (`^2.32.0`) in `services/ui` and `services/backoffice` (`Auth0Provider`, `useAuth0`, `loginWithRedirect`, `getAccessTokenSilently`, `logout`) when in `auth0` mode while keeping the local `dev_bypass` provider when in `dev_bypass` mode.
2. In `scripts/setup_auth0.py`, set only namespaced custom claims (`https://aiorg.ceptionlabs.ai/email`, `https://aiorg.ceptionlabs.ai/email_verified`, `https://aiorg.ceptionlabs.ai/name`, `https://aiorg.ceptionlabs.ai/groups`) in `aiorg-enrich-token-claims` (relying on native Auth0 `sub` and `org_id`).
3. Configure `initiate_login_uri = "https://app.aiorg.ceptionlabs.ai"` on the Customer SPA client in `scripts/setup_auth0.py`, and forward `?invitation` and `?organization` query params into `loginWithRedirect({ authorizationParams: { invitation, organization } })` in `services/ui/code/src/lib/auth.tsx`.
4. Add `sync_self_signup_policy(allow_self_signup=...)` and `add_organization_members(auth0_org_id=..., user_ids=...)` (plus enabling the default DB connection on newly created Organizations) to `services/api/code/aiorg/auth0_mgmt.py`, and invoke them from `backoffice.update_signup_settings` and `nodes.onboard_self_serve_tenant` (`POST /v1/onboarding/tenant`).
**Cost of changing:** Adds `services/ui/code/package.json`, `services/ui/code/package-lock.json`, `services/backoffice/code/package.json`, and `services/backoffice/code/package-lock.json` to `touch_list.modify` and Steps 4A/4B.
**Status:** ✅ applied

## Accepted as-is

- **Declarative Starter Org Graph Blueprints (`services/api/code/aiorg/blueprints/b2b_saas_default.json` + `materialize_starter_graph`):** Settled in `decision_log.md` (`Grooming Decisions #1`) so new customer tenants receive a clean starter topology decoupled from `dogfood` sample fixtures and ready for multiple starter blueprints.
- **`httpx`-based `aiorg/auth0_mgmt.py` with deterministic local fallback when Management API credentials are unset:** Matches `scripts/setup_stripe_sandbox.py` and `aiorg/billing.py` conventions so offline `pytest` and Playwright E2E suites run without external network calls while production uses live Auth0 Management API v2.
