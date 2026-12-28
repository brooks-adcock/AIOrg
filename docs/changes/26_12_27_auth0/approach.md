# Approach — Auth0 Integration, Directory Sync, Dev Persona Switcher & Tenant Onboarding (`26_12_27_auth0`)

## Overview

We will implement production Auth0 authentication, directory sync, Early Access (EA) tenant provisioning, self-service Enterprise SSO, and local `dev_bypass` persona/tenant switching across six logical slices:

1. **Database Schema & Cross-Tenant `SECURITY DEFINER` Functions (`services/db/migrations/013_auth0_and_tenant_onboarding.sql`)** — Add `tenants.auth0_org_id`, extend `platform_billing_settings` with `default_starter_tokens` (`1,000,000.00`) and `allow_self_signup` (`false`), create RLS-isolated `tenant_users`, `tenant_invitations`, and `tenant_sso_connections` tables, and add narrowly scoped `SECURITY DEFINER` functions for pre-RLS Auth0 org lookup, self-signup gating, and Backoffice EA tenant creation/signup settings.
2. **One-Time Auth0 Tenant Bootstrap (`scripts/setup_auth0.py`), Management API Client (`aiorg/auth0_mgmt.py`) & Security Audit Logger (`aiorg/security_audit.py`)** — Provide a stdlib-only idempotent setup script modeled on `scripts/setup_stripe_sandbox.py`, an `httpx`-based Auth0 Management API client with cached M2M tokens and deterministic local fallback when Management API credentials are unset, and a structured `aiorg-prod-security-audit` logger (`logging.getLogger("aiorg.security_audit")`).
3. **Runtime Auth0 JWT Verification (`AUTH_MODE=auth0`), Directory Sync & `/v1/auth/*` Endpoints** — Implement `Auth0IdentityProvider.resolve()` in `services/api/code/aiorg/auth.py` using `PyJWT[crypto]==2.10.1` (`PyJWKClient`), auto-upsert `tenant_users`, auto-claim pending `tenant_invitations` by verified email, reconcile `rbac_groups.idp_group_name` claims, expose `GET /v1/auth/config`, `GET /v1/auth/me` (via `get_me_context`), and `GET /v1/auth/dev-personas`, provide `get_onboarding_principal` for pre-tenant self-signup while keeping `get_auth_context` strictly tenant-scoped, and wire structured security audit events across `auth.py`, `backoffice_auth.py`, `nodes.py`, `secrets.py`, `handlers/secrets.py`, `access_tokens.py`, and `backoffice.py`.
4. **Declarative Starter Org Graph Blueprints (`aiorg/blueprints/`), Backoffice EA Tenant Enablement & Post-EA Self-Signup** — Extract the clean starter topology into versioned JSON blueprint files (`services/api/code/aiorg/blueprints/b2b_saas_default.json`) and a compact materializer (`services/api/code/aiorg/blueprints/__init__.py:materialize_starter_graph`, re-exported as `seed_tenant_starter_graph` in `aiorg/seed.py`) that reuses `seed.py` helpers (`_ensure_node_templates`, `crm.ensure_crm_collections`, `_ensure_crm_collection_canvas_metadata`, `recompute_agent_dependencies`, `_ensure_rbac_group`, `_ensure_swimlane_permissions`) to materialize starter nodes/wiring/guidance + `Agent Supervisor` + default RBAC groups with empty collections, non-supervisor agents disabled, tenant-scoped surface keys `pk_<slug>_*`, and zero bootstrap usage debit before crediting starter tokens once via `grant_tenant_starter_tokens`; restrict `POST /v1/seed/dogfood` and `org-graph.tsx` auto-seeding to `dogfood`; add `POST /v1/backoffice/tenants` and `GET/PATCH /v1/backoffice/signup-settings` (with `blueprint_slug` support and `backoffice.record_audit_event`); and add `POST /v1/onboarding/tenant` gated by `allow_self_signup`.
5. **Customer `Users & Access` Directory, Invitations, Last-Admin Lockout Protection & Self-Service Enterprise SSO** — Add `/v1/rbac/users`, `/v1/rbac/invitations`, and `/v1/rbac/sso-connections` endpoints in `aiorg/nodes.py` and `handlers/nodes.py`, enforce last-admin lockout protection on user removal and group mutation, cascade user removal to revoke the user's `mcp_oauth_grants` and `api_keys` in that tenant, and extend `backoffice.purge_tenant()` to best-effort delete the tenant's Auth0 Organization.
6. **Customer SPA (`services/ui`) & Backoffice SPA (`services/backoffice`) Auth, Dev Persona Switcher & Admin Surfaces** — Add standard `@auth0/auth0-react` (`^2.32.0`) Universal Login (`Auth0Provider`, `loginWithRedirect` with `?invitation` & `?organization` forwarding, `getAccessTokenSilently`, `logout`) + `dev_bypass` auto-login and Header User/Dev Switchers in both SPAs, centralize `Authorization: Bearer` / `X-Dev-*` injection via `window.fetch` wrapper (`services/ui`) and `apiFetch` (`services/backoffice`), extend `Users & Access` with Team Members & Invitations, Enterprise SSO Connections, and `idp_group_name` editing, and add EA tenant creation + signup settings controls in `services/backoffice`.

## Delegation & Verification Rule (Hard Invariant)

Implementation work and test authoring are strictly separated across subagent delegations:
1. **Implementation Delegees (`Impl Delegee`)** build only production code, migrations, configuration, scripts, or docs. They **never** write or edit test files (`tests/*`, `e2e/*`, `*.spec.ts`, `test_*.py`).
2. **Test Delegees (`Test Delegee`)** are separate subagents that author unit, integration, and Playwright E2E tests directly from the PRD, contract, and API/UI specifications — never by mirroring implementation internals — to objectively verify each phase before dependent work builds on top.

---

## Where the Code Goes

### 1. Environment, Dependencies & One-Time Auth0 Setup (`devops/`, `services/`, `scripts/`)

- **`devops/local/.env` (modify), `devops/prod/.env` (modify), `services/docker-compose.dev.yml` (modify):**
  - Keep `AUTH_MODE=dev_bypass` and `BACKOFFICE_AUTH_MODE=dev_bypass` in `devops/local/.env` (`AUTH_MODE=auth0` and `BACKOFFICE_AUTH_MODE=auth0` in `devops/prod/.env`).
  - Declare and pass through `AUTH0_DOMAIN`, `AUTH0_AUDIENCE` (`https://api.aiorg.ceptionlabs.ai`), `AUTH0_CLIENT_ID`, `AUTH0_MGMT_CLIENT_ID`, `AUTH0_MGMT_CLIENT_SECRET`, `BACKOFFICE_AUTH0_DOMAIN`, `BACKOFFICE_AUTH0_AUDIENCE` (`aiorg-backoffice`), `BACKOFFICE_AUTH0_CLIENT_ID`, `VITE_AUTH_MODE`, `VITE_AUTH0_DOMAIN`, `VITE_AUTH0_CLIENT_ID`, `VITE_AUTH0_AUDIENCE`, `VITE_BACKOFFICE_AUTH_MODE`, `VITE_BACKOFFICE_AUTH0_DOMAIN`, `VITE_BACKOFFICE_AUTH0_CLIENT_ID`, and `VITE_BACKOFFICE_AUTH0_AUDIENCE`.
- **`services/api/requirements.txt` (modify):**
  - Add `PyJWT[crypto]==2.10.1` so `jwt` and `jwt.PyJWKClient` (used by both `aiorg/auth.py` and `aiorg/backoffice_auth.py`) are installed with RSA (`RS256`) cryptographic support.
- **`scripts/setup_auth0.py` (create):**
  - Modeled on `scripts/setup_stripe_sandbox.py` (stdlib `urllib.request`, `json`, `os`, `sys`; executable via `eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_auth0.py`).
  - Reads `AUTH0_DOMAIN`, `AUTH0_MGMT_CLIENT_ID`, and `AUTH0_MGMT_CLIENT_SECRET` from environment; exits with a clear actionable error if any are missing or unresolved (`dl://`).
  - Exchanges M2M credentials at `https://{AUTH0_DOMAIN}/oauth/token` for `https://{AUTH0_DOMAIN}/api/v2/` and idempotently reconciles:
    1. Resource Server `AIOrg Customer API` (`identifier = "https://api.aiorg.ceptionlabs.ai"`, `signing_alg = "RS256"`, `allow_offline_access = true`).
    2. Resource Server `AIOrg Backoffice API` (`identifier = "aiorg-backoffice"`, `signing_alg = "RS256"`, `allow_offline_access = true`).
    3. SPA Application `AIOrg Customer Web` (`app_type = "spa"`, `token_endpoint_auth_method = "none"`, PKCE, `initiate_login_uri = "https://app.aiorg.ceptionlabs.ai"`, callbacks/web origins/logout URLs for `https://app.aiorg.ceptionlabs.ai`, `http://localhost:3000`, `http://127.0.0.1:3000`, `organization_usage = "require"`, `organization_require_behavior = "pre_login_prompt"`).
    4. SPA Application `AIOrg Backoffice Web` (`app_type = "spa"`, `token_endpoint_auth_method = "none"`, PKCE, `initiate_login_uri = "https://backoffice.aiorg.ceptionlabs.ai"`, callbacks/web origins/logout URLs for `https://backoffice.aiorg.ceptionlabs.ai`, `http://localhost:3002`, `http://127.0.0.1:3002`).
    5. Post-Login Action `aiorg-enrich-token-claims` (deployed and bound to the `post-login` trigger) setting namespaced custom claims `https://aiorg.ceptionlabs.ai/email`, `https://aiorg.ceptionlabs.ai/email_verified`, `https://aiorg.ceptionlabs.ai/name`, and `https://aiorg.ceptionlabs.ai/groups` onto access tokens (while `sub` and `org_id` are stamped natively by Auth0).
    6. Early Access signup policy on `Username-Password-Authentication` (`options.disable_signup = true`, enabling connection on the Customer and Backoffice SPAs + `dogfood` Organization).
    7. Starter Auth0 Organization `dogfood` (`display_name = "AIOrg Dogfood"`, with `Username-Password-Authentication` enabled on the Organization). If `DATABASE_URL` is reachable, updates `tenants.auth0_org_id` for `slug = 'dogfood'`.
  - Prints a single non-secret JSON summary (`auth0_domain`, `customer_api_audience`, `backoffice_api_audience`, `customer_spa_client_id`, `backoffice_spa_client_id`, `dogfood_auth0_org_id`, `action_id`).

### 2. Database Migration (`services/db/migrations/013_auth0_and_tenant_onboarding.sql` & `services/db/Dockerfile.dev`)

- **`tenants` extension:**
  - `auth0_org_id text unique` (with partial index `idx_tenants_auth0_org_id on tenants (auth0_org_id) where auth0_org_id is not null`).
- **`platform_billing_settings` extension (`where id = true`):**
  - `default_starter_tokens numeric(18, 2) not null default 1000000.00 check (default_starter_tokens >= 0)`
  - `allow_self_signup boolean not null default false`
- **Tenant-scoped tables with `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` (`tenant_isolation` policy on `current_tenant_id()`, `SELECT, INSERT, UPDATE, DELETE` granted to `app_user`):**
  - `tenant_users`: `tenant_id uuid not null references tenants(id) on delete cascade`, `user_id text not null`, `email text not null`, `display_name text`, `status text not null default 'active' check (status in ('active', 'suspended'))`, `first_seen_at timestamptz not null default now()`, `last_seen_at timestamptz not null default now()`, `created_at timestamptz not null default now()`, `updated_at timestamptz not null default now()`, `primary key (tenant_id, user_id)`, index on `(tenant_id, lower(email))`.
  - `tenant_invitations`: `id uuid primary key`, `tenant_id uuid not null references tenants(id) on delete cascade`, `email text not null`, `group_ids uuid[] not null default '{}'`, `auth0_invitation_id text`, `invite_url text`, `invited_by text not null`, `status text not null default 'pending' check (status in ('pending', 'accepted', 'revoked', 'expired'))`, `expires_at timestamptz not null default (now() + interval '7 days')`, `accepted_by_user_id text`, `accepted_at timestamptz`, `created_at timestamptz not null default now()`, `updated_at timestamptz not null default now()`, unique partial index `idx_tenant_invitations_pending_email on tenant_invitations (tenant_id, lower(email)) where status = 'pending'`.
  - `tenant_sso_connections`: `id uuid primary key`, `tenant_id uuid not null references tenants(id) on delete cascade`, `name text not null`, `display_name text not null`, `strategy text not null check (strategy in ('oidc', 'samlp', 'waad', 'google-apps', 'okta'))`, `auth0_connection_id text unique`, `status text not null default 'pending_setup' check (status in ('pending_setup', 'active', 'disabled'))`, `domains text[] not null default '{}'`, `show_as_button boolean not null default true`, `assign_membership_on_login boolean not null default true`, `ticket_url text`, `ticket_expires_at timestamptz`, `metadata jsonb not null default '{}'::jsonb`, `created_by text not null`, `created_at timestamptz not null default now()`, `updated_at timestamptz not null default now()`, `unique (tenant_id, name)`.
- **`SECURITY DEFINER` Functions (`SET search_path = public`, granted to `app_user`):**
  - `resolve_tenant_by_auth0_org_id(p_auth0_org_id text) returns table(id uuid, slug text, name text, status text)` — pre-RLS lookup by `tenants.auth0_org_id` for `Auth0IdentityProvider.resolve()`.
  - `set_tenant_auth0_org_id(p_tenant_id uuid, p_auth0_org_id text) returns void` — updates `tenants.auth0_org_id` when `current_tenant_id() = p_tenant_id` or from Backoffice provisioning.
  - `get_public_signup_settings() returns table(allow_self_signup boolean, default_starter_tokens numeric(18, 2))` — reads `platform_billing_settings` (`where id = true`) for `GET /v1/auth/config` and `POST /v1/onboarding/tenant`.
  - `backoffice_get_signup_settings() returns table(default_starter_tokens numeric(18, 2), allow_self_signup boolean, updated_by text, updated_at timestamptz)` — reads `platform_billing_settings` (`where id = true`) for Backoffice.
  - `backoffice_update_signup_settings(p_default_starter_tokens numeric(18, 2), p_allow_self_signup boolean, p_staff_email text) returns table(default_starter_tokens numeric(18, 2), allow_self_signup boolean, updated_by text, updated_at timestamptz)` — updates `platform_billing_settings` (`where id = true`; audit logging is recorded via `backoffice.record_audit_event` with `action = 'signup_settings.update'`).
  - `backoffice_create_tenant(p_id uuid, p_slug text, p_name text, p_auth0_org_id text) returns table(id uuid, slug text, name text, status text, auth0_org_id text, token_balance numeric(18, 2), created_at timestamptz)` — inserts the active tenant row with `token_balance = 0` (audit logging is recorded via `backoffice.record_audit_event` with `action = 'tenant.create'`).
  - `create_self_serve_tenant(p_id uuid, p_slug text, p_name text, p_auth0_org_id text) returns table(id uuid, slug text, name text, status text, auth0_org_id text, token_balance numeric(18, 2), created_at timestamptz)` — verifies `platform_billing_settings.allow_self_signup = true` (`where id = true`, raising `self_signup_disabled` otherwise) and inserts the active tenant row with `token_balance = 0`.
  - `grant_tenant_starter_tokens(p_tenant_id uuid, p_amount_tokens numeric(18, 2), p_ledger_entry_id uuid, p_actor_id text, p_description text) returns table(token_balance numeric(18, 2), ledger_entry_id uuid)` — sets `tenants.token_balance = round(coalesce(p_amount_tokens, 0), 2)` and inserts the single `'seed_grant'` row in `billing_ledger_entries` when `p_amount_tokens > 0` after `materialize_starter_graph` has wiped bootstrap usage rows.
  - Update `backoffice_list_tenants()`, `backoffice_get_tenant_detail(p_tenant_id uuid)`, and `backoffice_mark_tenant_purged(p_tenant_id uuid)` (`012_backoffice_functions.sql:39,92,579`) so `auth0_org_id` is included in tenant list/detail metadata and `backoffice_mark_tenant_purged` deletes `tenant_sso_connections`, `tenant_invitations`, and `tenant_users` rows for `p_tenant_id` and clears `auth0_org_id = null` on the tombstoned `tenants` row.

### 3. Backend Services (`services/api/code/aiorg/` & `services/api/code/handlers/`)

- **`services/api/code/aiorg/security_audit.py` (create):**
  - Dedicated logger `logging.getLogger("aiorg.security_audit")` emitting structured JSON lines with `log_group = "aiorg-prod-security-audit"`, `timestamp`, `event_type`, `tenant_id`, `actor_id`, `ip_address`, `outcome` (`"success"` | `"denied"` | `"failure"`), and `detail` (redacting secret values, raw tokens, and keys).
  - Helper `emit_security_audit(event_type: str, *, tenant_id: UUID | str | None = None, actor_id: str | None = None, ip_address: str | None = None, outcome: str = "success", detail: dict[str, Any] | None = None) -> None`.
- **`services/api/code/aiorg/auth0_mgmt.py` (create):**
  - Thin `httpx`-based Auth0 Management API client reading `AUTH0_DOMAIN`, `AUTH0_MGMT_CLIENT_ID`, `AUTH0_MGMT_CLIENT_SECRET`, and `AUTH0_CLIENT_ID` from env.
  - Caches M2M bearer tokens in memory until 60s before `exp`.
  - Provides:
    - `ensure_organization(*, slug: str, display_name: str) -> dict[str, Any]` (`id`, `name`, `display_name`; also enables the default `Username-Password-Authentication` connection on the Organization via `/api/v2/organizations/{id}/enabled_connections`)
    - `delete_organization(auth0_org_id: str) -> None`
    - `add_organization_members(*, auth0_org_id: str, user_ids: list[str]) -> None` (`POST /api/v2/organizations/{id}/members`)
    - `sync_self_signup_policy(*, allow_self_signup: bool) -> dict[str, Any]` (updates `Username-Password-Authentication` `options.disable_signup = not allow_self_signup` and Customer SPA `organization_usage = "allow"` when `allow_self_signup` is `True` vs. `"require"` when `False`)
    - `create_organization_invitation(*, auth0_org_id: str, inviter_name: str, invitee_email: str, client_id: str | None = None, roles: list[str] | None = None) -> dict[str, Any]` (`id`, `invitation_url`, `expires_at`)
    - `revoke_organization_invitation(*, auth0_org_id: str, auth0_invitation_id: str) -> None`
    - `remove_organization_member(*, auth0_org_id: str, user_id: str) -> None`
    - `create_enterprise_sso_connection(*, auth0_org_id: str, tenant_slug: str, name: str, display_name: str, strategy: str, domains: list[str], show_as_button: bool, assign_membership_on_login: bool, options: dict[str, Any] | None = None) -> dict[str, Any]` (`auth0_connection_id`, `status`, `ticket_url`, `ticket_expires_at`, `metadata`)
    - `update_enterprise_sso_connection(*, auth0_org_id: str, auth0_connection_id: str, display_name: str | None, domains: list[str] | None, show_as_button: bool | None, assign_membership_on_login: bool | None, status: str | None) -> dict[str, Any]`
    - `delete_enterprise_sso_connection(*, auth0_org_id: str, auth0_connection_id: str) -> None`
  - When `AUTH0_MGMT_CLIENT_ID` / `AUTH0_MGMT_CLIENT_SECRET` are not configured in local dev/test, returns deterministic synthetic Auth0 IDs (`org_local_<slug>`, `inv_local_<id>`, `con_local_<id>`, and local `/login?invite=...` or `/sso-setup/...` URLs) so local and integration tests exercise the full flow without external network calls.
- **`services/api/code/aiorg/auth.py` (modify):**
  - Keep all existing `AuthContext` fields (`tenant_id`, `actor_id`, `tenant_slug`, `mode`, `group_ids`, `group_slugs`, `is_admin`, `can_manage_secrets`, `token_scope`, `auth_channel`) and add `email: str | None = None`, `display_name: str | None = None`, and `@property def is_tenant_admin(self) -> bool: return self.is_admin`.
  - In `DevBypassIdentityProvider.resolve()`:
    - Read optional `X-Dev-Email` and `X-Dev-Name` headers (defaulting to `actor_id if "@" in actor_id else f"{actor_id}@{resolved_slug}.local"` and `actor_id`), upsert `tenant_users` (rejecting suspended users with `403`), auto-claim any matching pending `tenant_invitations` by email before resolving group membership, and populate `AuthContext.email` and `AuthContext.display_name`.
  - Implement `Auth0IdentityProvider.resolve()`:
    - Extract `Authorization: Bearer <jwt>` (excluding `aiorg_pat_*` and `aiorg_mcp_*`, which are handled in `get_auth_context()` via `_resolve_aiorg_bearer()`).
    - Verify `RS256` signature against cached `PyJWKClient(f"https://{domain}/.well-known/jwks.json")`, verifying `iss` (`https://{domain}/`), `aud` (`AUTH0_AUDIENCE`), and `exp`. On failure, call `emit_security_audit("auth.jwt_invalid", outcome="denied", ...)` and raise `401 Unauthorized`.
    - Extract `sub` (`actor_id`), `email` (`claims.get("email") or claims.get("https://aiorg.ceptionlabs.ai/email")`), `name` (`claims.get("name") or claims.get("https://aiorg.ceptionlabs.ai/name")`), `org_id` (`claims.get("org_id") or claims.get("https://aiorg.ceptionlabs.ai/org_id")`), and IdP groups (`claims.get("https://aiorg.ceptionlabs.ai/groups") or claims.get("groups")`).
    - Keep `get_auth_context` strictly tenant-scoped: resolve tenant via `resolve_tenant_by_auth0_org_id(org_id)`. If `org_id` is missing or tenant is not found, emit `emit_security_audit("auth.tenant_unresolved", outcome="denied", ...)` and raise `403 Forbidden`. If `tenant["status"] != "active"`, emit `emit_security_audit("auth.tenant_suspended", outcome="denied", ...)` and raise `403 Forbidden ("tenant is suspended")`.
    - Provide a dedicated `get_onboarding_principal` (and `get_me_context`) dependency in `auth.py` used only by `POST /v1/onboarding/tenant` and `GET /v1/auth/me` so an authenticated user whose JWT does not yet carry an `org_id` can check `/v1/auth/me` or create a self-serve tenant without weakening `get_auth_context` on tenant-scoped `/v1/*` routes.
    - Under `db.connect(tenant_id=tenant_id)`:
      - Upsert `tenant_users` (`last_seen_at = now()`, `email`, `display_name`; reject if `tenant_users.status == 'suspended'` with `403`; also enforce `tenant_users.status != 'suspended'` in `_resolve_aiorg_bearer`).
      - Auto-claim any `tenant_invitations` where `lower(email) = lower(claims.email)` and `status = 'pending'` and `expires_at > now()`: insert `(tenant_id, group_id, actor_id)` into `rbac_group_members on conflict do nothing` for each `group_id` in `invitation.group_ids`, mark invitation `status = 'accepted'`, `accepted_by_user_id = actor_id`, `accepted_at = now()`, and emit `emit_security_audit("rbac.invitation.accepted", ...)`.
      - When the token includes an explicit IdP `groups` claim list, reconcile `rbac_groups` where `nullif(trim(idp_group_name), '') is not null`: add `(tenant_id, group.id, actor_id)` for groups whose `idp_group_name` is in the JWT's IdP `groups` claim, and remove `(tenant_id, group.id, actor_id)` for IdP-mapped groups (`nullif(trim(idp_group_name), '') is not null`) not present in the JWT's `groups` claim.
      - Load effective `group_ids`, `group_slugs`, `is_admin`, and `can_manage_secrets` via `_membership_group_rows`, `_rows_to_groups`, and `_permissions_from_group_rows`, and return `AuthContext`.
- **`services/api/code/handlers/auth.py` (create) & `services/api/code/app.py` (modify):**
  - Mount `auth_router`:
    - `GET /v1/auth/config` (unauthenticated): returns `{ "auth_mode": auth_mode(), "auth0_domain": ..., "auth0_client_id": ..., "auth0_audience": ..., "allow_self_signup": ..., "default_starter_tokens": ..., "available_blueprints": list_blueprints() }`.
    - `GET /v1/auth/me` (authenticated via `get_me_context`): returns `{ "actor_id": ..., "user_id": ..., "email": ..., "display_name": ..., "tenant_id": ..., "tenant_slug": ..., "is_admin": ..., "is_tenant_admin": ..., "can_manage_secrets": ..., "groups": ..., "group_slugs": ..., "swimlane_permissions": ..., "department_permissions": ..., "auth_mode": auth_mode() }` (also enriching `nodes.get_rbac_me` with `user_id`, `email`, `display_name`, and `auth_mode`).
    - `GET /v1/auth/dev-personas` (available only when `auth_mode() == "dev_bypass"`, returns `404` in `auth0` mode): lists active tenants (`id`, `slug`, `name`, `token_balance`) and available RBAC groups/personas for the active tenant so the Customer SPA Header Dev Switcher can switch tenants and personas without calling Backoffice APIs.
- **`services/api/code/aiorg/blueprints/b2b_saas_default.json` (create), `services/api/code/aiorg/blueprints/__init__.py` (create), `services/api/code/aiorg/seed.py` (modify) & `services/api/code/handlers/embed.py` (modify):**
  - Store the Clean Starter Org Graph blueprint declaratively in `services/api/code/aiorg/blueprints/b2b_saas_default.json` (starter context definitions, guidance/document starter markdown, agent definitions, edges, and default RBAC groups/swimlane permissions).
  - Implement `list_blueprints()`, `load_blueprint(blueprint_slug: str = "b2b_saas_default")`, and `materialize_starter_graph(conn, *, tenant_id: UUID, tenant_slug: str, blueprint_slug: str = "b2b_saas_default", initial_admin_user_id: str | None = None) -> dict[str, Any]` in `services/api/code/aiorg/blueprints/__init__.py` (re-exported as `seed_tenant_starter_graph` in `services/api/code/aiorg/seed.py`), reusing `seed.py` helpers (`_ensure_node_templates`, `crm.ensure_crm_collections`, `_ensure_crm_collection_canvas_metadata`, `recompute_agent_dependencies`, `_ensure_rbac_group`, `_ensure_swimlane_permissions`):
    - Seeds node templates (`_ensure_node_templates`), platform Tavus connection, starter context nodes from the blueprint (empty collections, guidance/document starter markdown), empty CRM collections (`crm.ensure_crm_collections` + `_ensure_crm_collection_canvas_metadata`), starter agents & edges from the blueprint (with all non-supervisor agents set to `is_enabled = False`), `Agent Supervisor` (`is_enabled = True`), tenant-unique surfaces (`pk_{tenant_slug}_inbound_sdr` and `pk_{tenant_slug}_in_app_support`), and default RBAC groups (`admins`, `security-it`, plus the 6 department groups, adding `initial_admin_user_id` to `admins` when supplied).
    - Wipes any bootstrap `usage_events`, `billing_ledger_entries`, and `agent_runs` created for `tenant_id` during the starter graph commit and resets `tenants.token_balance = 0` so the tenant starts with zero prior usage before `grant_tenant_starter_tokens` records its starter token credit.
  - Keep `seed_dogfood(reset: bool = False)` for the `dogfood` tenant with full sample transcripts, CRM accounts/opportunities/contacts, Zendesk issues, flags, and `5,000,000` `seed_grant`.
  - In `services/api/code/handlers/embed.py:515` (`POST /v1/seed/dogfood`): check `X-Tenant-Slug` (if provided) and reject non-`dogfood` tenants with `403 Forbidden`.
- **`services/api/code/aiorg/backoffice.py` (modify) & `services/api/code/handlers/backoffice.py` (modify):**
  - `get_signup_settings()` / `GET /v1/backoffice/signup-settings`: returns `{ "default_starter_tokens": float, "allow_self_signup": bool, "available_blueprints": list_blueprints(), "updated_by": ..., "updated_at": ... }`.
  - `update_signup_settings(*, default_starter_tokens: float | None, allow_self_signup: bool | None, staff: BackofficeStaffContext, reason: str)` / `PATCH /v1/backoffice/signup-settings`: validates mandatory `reason`, updates `platform_billing_settings` via `backoffice_update_signup_settings`, calls `auth0_mgmt.sync_self_signup_policy(allow_self_signup=...)` when `allow_self_signup` changes, records the audit entry via `record_audit_event(..., action="signup_settings.update")` + `emit_security_audit("backoffice.signup_settings.update", ...)`, and returns updated settings.
  - `create_tenant(*, name: str, slug: str, initial_tokens: float | None, admin_email: str | None, blueprint_slug: str = "b2b_saas_default", staff: BackofficeStaffContext, reason: str)` / `POST /v1/backoffice/tenants`:
    - Validates `slug` (`^[a-z0-9][a-z0-9-]{1,62}$`), `name`, `blueprint_slug`, and mandatory `reason`.
    - Defaults `initial_tokens` to `platform_billing_settings.default_starter_tokens` when `initial_tokens is None`.
    - Calls `auth0_mgmt.ensure_organization(slug=slug, display_name=name)` to provision the Auth0 Organization (`auth0_org_id`).
    - Calls `backoffice_create_tenant(...)` to create the active tenant row (`token_balance = 0`).
    - Under `db.connect(tenant_id=tenant_id)`, runs `materialize_starter_graph(conn, tenant_id=tenant_id, tenant_slug=slug, blueprint_slug=blueprint_slug, initial_admin_user_id="dev-admin")`, then calls `grant_tenant_starter_tokens` once to set `tenants.token_balance = initial_tokens` and insert the single `'seed_grant'` row in `billing_ledger_entries` (when `initial_tokens > 0`).
    - If `admin_email` is provided, creates an initial `tenant_invitations` row assigned to the `admins` group and triggers `auth0_mgmt.create_organization_invitation(...)`.
    - Records the audit entry via `record_audit_event(..., action="tenant.create")` and emits `emit_security_audit("backoffice.tenant.create", ...)`.
  - In `purge_tenant()` (`POST /v1/backoffice/tenants/{tenant_id}/purge`): if the purged tenant had a non-null `auth0_org_id`, best-effort call `auth0_mgmt.delete_organization(auth0_org_id)` and emit `emit_security_audit("backoffice.tenant.purge", ...)`.
  - Also emit `emit_security_audit` on `flag_tenant_for_deletion`, `restore_tenant`, `adjust_tenant_tokens`, `update_global_margin`, and `update_tenant_margin`.
- **`services/api/code/aiorg/nodes.py` (modify) & `services/api/code/handlers/nodes.py` (modify):**
  - **Self-Serve Onboarding (`POST /v1/onboarding/tenant`, authenticated via `get_onboarding_principal`):**
    - Checks `get_public_signup_settings()`; if `allow_self_signup` is `false`, raises `403 Forbidden ("Self-service signup is disabled during Early Access")`.
    - Validates `name`, `slug`, and optional `blueprint_slug` (`"b2b_saas_default"`), creates the Auth0 Organization via `auth0_mgmt.ensure_organization` and adds `principal.actor_id` to the Auth0 Organization via `auth0_mgmt.add_organization_members(auth0_org_id=auth0_org_id, user_ids=[principal.actor_id])`, calls `create_self_serve_tenant(...)`, materializes the starter blueprint (`materialize_starter_graph(..., blueprint_slug=blueprint_slug, initial_admin_user_id=principal.actor_id)`), calls `grant_tenant_starter_tokens` for `default_starter_tokens`, upserts the caller into `tenant_users`, and returns the new tenant summary with `token_balance = default_starter_tokens` and `auth0_org_id`.
  - **Team Member Directory (`GET /v1/rbac/users`, `DELETE /v1/rbac/users/{user_id}`):**
    - `list_tenant_users(conn, tenant_id)`: joins `tenant_users` and `rbac_group_members` / `rbac_groups` so every active member (whether first seen via login or seeded in `rbac_group_members`) is returned with `user_id`, `email`, `display_name`, `status`, `groups` (`[{id, slug, name, is_tenant_admin}]`), and `last_seen_at`.
    - `remove_tenant_user(conn, *, tenant_id: UUID, user_id: str, actor_id: str)` (requires `auth.is_admin`):
      - Checks last-admin lockout: counts distinct remaining users in `rbac_group_members` belonging to groups with `is_tenant_admin = true` excluding `user_id`. If `0` and `user_id` is currently a tenant admin, raises `ValueError("Cannot remove the last tenant administrator")` → `400 Bad Request`.
      - Calls `auth0_mgmt.remove_organization_member` (if tenant has `auth0_org_id`).
      - Deletes user from `rbac_group_members` and `tenant_users`.
      - Revokes all active `mcp_oauth_grants` (`set revoked_at = now() where tenant_id = %s and user_id = %s and revoked_at is null`) and `api_keys` (`set revoked_at = now() where tenant_id = %s and user_id = %s and revoked_at is null`).
      - Emits `emit_security_audit("rbac.user.removed", ...)`.
  - **Last-Admin Guard & Nullable `idp_group_name` Normalization on `create_rbac_group`, `patch_rbac_group` (`PATCH /v1/rbac/groups/{group_id}`), and `delete_rbac_group` (`DELETE /v1/rbac/groups/{group_id}`):**
    - Normalize `idp_group_name = (str(raw).strip() or None) if raw is not None else None` in both `create_rbac_group` and `patch_rbac_group`, and allow `PATCH` to set `idp_group_name = NULL` when cleared.
    - Before replacing `members` on an `is_tenant_admin = true` group (or setting `is_tenant_admin = false` or deleting the group), verifies that at least one user will remain in an `is_tenant_admin = true` group for the tenant; otherwise raises `ValueError("Cannot remove the last tenant administrator")` → `400 Bad Request`.
    - Emits `emit_security_audit("rbac.group.updated" / "rbac.group.created" / "rbac.group.deleted", ...)`.
  - **Invitations (`GET /v1/rbac/invitations`, `POST /v1/rbac/invitations`, `DELETE /v1/rbac/invitations/{invitation_id}`):**
    - Requires `auth.is_admin` for `POST` and `DELETE`.
    - Validates `email` and `group_ids` (defaulting to the `admins` group if `group_ids` is empty and no group is specified, or validating all `group_ids` belong to `tenant_id`).
    - Calls `auth0_mgmt.create_organization_invitation(...)`, inserts into `tenant_invitations`, and emits `emit_security_audit("rbac.invitation.created", ...)`.
    - `DELETE /v1/rbac/invitations/{invitation_id}` marks `status = 'revoked'`, calls `auth0_mgmt.revoke_organization_invitation(...)`, and emits `emit_security_audit("rbac.invitation.revoked", ...)`.
  - **Self-Service Enterprise SSO Connections (`GET /v1/rbac/sso-connections`, `POST /v1/rbac/sso-connections`, `PATCH /v1/rbac/sso-connections/{connection_id}`, `DELETE /v1/rbac/sso-connections/{connection_id}`):**
    - Requires `auth.is_admin` for `POST`, `PATCH`, `DELETE`.
    - `POST`: validates `strategy in ('oidc', 'samlp', 'waad', 'google-apps', 'okta')`, `display_name`, and `domains`, calls `auth0_mgmt.create_enterprise_sso_connection(...)`, stores the row in `tenant_sso_connections` (including self-service `ticket_url` when generated), and emits `emit_security_audit("rbac.sso_connection.created", ...)`.
    - `PATCH`: updates connection settings/status via `auth0_mgmt.update_enterprise_sso_connection(...)`, updates `tenant_sso_connections`, and emits `emit_security_audit("rbac.sso_connection.updated", ...)`.
    - `DELETE`: deletes connection via `auth0_mgmt.delete_enterprise_sso_connection(...)`, deletes row from `tenant_sso_connections`, and emits `emit_security_audit("rbac.sso_connection.deleted", ...)`.
- **Security Audit Wiring in `secrets.py`, `handlers/secrets.py`, `nodes.py` & `access_tokens.py` (modify):**
  - Emit structured `aiorg-prod-security-audit` events on secret creation, rotation, and deletion (`services/api/code/aiorg/secrets.py`, keeping `actor_id: str | None = None` optional and passing `actor_id=auth.actor_id` from `services/api/code/handlers/secrets.py`), on secret attachment (`secrets.attached` in `services/api/code/aiorg/nodes.py` when `connection_id` is bound), and on PAT / MCP OAuth grant creation and revocation (`services/api/code/aiorg/access_tokens.py`).

### 4. Customer SPA (`services/ui/code/`)

- **`services/ui/code/package.json` & `services/ui/code/package-lock.json` (modify):**
  - Add `@auth0/auth0-react` (`^2.32.0`).
- **`services/ui/code/src/lib/auth.tsx` (create):**
  - Provides `AuthProvider` and `useAuth()` hook, wrapping `@auth0/auth0-react`'s `Auth0Provider` and `useAuth0()` when in `auth0` mode and running the local `dev_bypass` provider when in `dev_bypass` mode.
  - Installs a single idempotent `window.fetch` interceptor for requests targeting `apiBase`:
    - In `dev_bypass` mode: defaults on initial load to signed-in `tenantSlug = "dogfood"`, `actorId = "dev-admin"`, `groups = ["admins"]`. When an explicit dev override is active in `localStorage` (`aiorg.dev_auth`), attaches `X-Tenant-Slug`, `X-Dev-User-Id`, `X-Dev-Group-Slug`, and `X-Dev-Email` (omitting them on the unmodified default `dogfood`/`dev-admin` state so Playwright `page.route` header overrides in existing E2E specs work without header-case collisions).
    - In `auth0` mode: retrieves the access token via `@auth0/auth0-react`'s `getAccessTokenSilently()` and attaches `Authorization: Bearer <access_token>` and `X-Tenant-Slug` from the active Auth0 session.
  - In `auth0` mode: uses `@auth0/auth0-react` (`Auth0Provider`, `loginWithRedirect`, `getAccessTokenSilently`, `logout`), automatically forwards `?invitation=<ticket>&organization=<org_id>` query parameters to `loginWithRedirect({ authorizationParams: { invitation, organization } })` for standard Auth0 Organization invitation acceptance, and preserves `?oauth_authorize=1` query params across `appState.returnTo` so `OAuthConsentDialog` opens seamlessly after authentication.
  - In `dev_bypass` mode, when the user explicitly clicks **Sign Out**, renders a clean Dev Sign-In screen with one-click persona buttons (`Sign in as Admin (dev-admin)`, `Sign in as Sales (alice@dogfood.local)`, `Sign in as Engineering (bob@dogfood.local)`) so sign-out/sign-in flows can be tested locally.
- **`services/ui/code/src/components/app-shell.tsx` (modify), `services/ui/code/src/components/providers.tsx` (modify), `services/ui/code/src/App.tsx` (modify):**
  - Wrap `App` with `AuthProvider`.
  - Add a compact **User / Dev Switcher** dropdown in the `AppShell` header (next to the theme toggle):
    - Displays current user (`actor_id` / `email`), active tenant badge (`tenant_slug`), and role badge (`Admin` / group count).
    - In `dev_bypass` mode: quick-switch Persona (`dev-admin (Admin)`, `alice@dogfood.local (Sales)`, `bob@dogfood.local (Engineering)`, `carol@dogfood.local (Read-Only)`), quick-switch Tenant (populated from `GET /v1/auth/dev-personas`, invalidating all TanStack Query caches via `queryClient.invalidateQueries()`, refreshing `/v1/rbac/me` + `/v1/auth/me` so `App.tsx` `isAdmin` and `canManageSecrets` update immediately, and closing any open node drawer on tenant switch), and **Sign Out**.
    - In `auth0` mode: displays authenticated user email, tenant slug, and **Sign Out**.
- **`services/ui/code/src/components/graph/org-graph.tsx` (modify):**
  - Guard the empty-graph `POST /v1/seed/dogfood` auto-seed fallback (line 172) so it only triggers when the active `tenant_slug === 'dogfood'`. Non-dogfood tenants never call `/v1/seed/dogfood`.
- **`services/ui/code/src/components/access/users-access-view.tsx` (modify):**
  - Add `idp_group_name` input to `NewGroupDialog` and `GroupCard` so admins can bind Auth0/IdP group claims to AIOrg RBAC groups.
  - Add **Team Members & Invitations** section:
    - Lists active `tenant_users` with email, user ID, group badges, and `Remove` button (disabled/guarded with clear error message if last admin).
    - Lists pending `tenant_invitations` with email, target groups, status/expiry, copyable invite link, and `Revoke` button.
    - `Invite Member` dialog (`email` + multi-select `group_ids`).
  - Add **Enterprise SSO Connections** section:
    - Lists `tenant_sso_connections` with display name, strategy badge (`OIDC`, `SAML`, `Okta`, `Microsoft Entra ID`, `Google Workspace`), verified email domains, status badge (`pending_setup`, `active`, `disabled`), copyable self-service setup `ticket_url` link, enable/disable toggle, and `Delete` button.
    - `Add SSO Connection` dialog (`display_name`, `name`, `strategy`, comma-separated `domains`, `show_as_button`, `assign_membership_on_login`, and optional OIDC `discovery_url`/`client_id` or SAML `metadata_url` for direct configuration vs. self-service ticket generation).

### 5. Backoffice SPA (`services/backoffice/code/`)

- **`services/backoffice/code/package.json` & `services/backoffice/code/package-lock.json` (modify):**
  - Add `@auth0/auth0-react` (`^2.32.0`).
- **`services/backoffice/code/src/lib/api.ts` (modify) & `services/backoffice/code/src/App.tsx` (modify):**
  - Wrap `services/backoffice/code/src/App.tsx` with `@auth0/auth0-react`'s `Auth0Provider` (`aud: aiorg-backoffice`) when `VITE_BACKOFFICE_AUTH_MODE === 'auth0'`, registering `getAccessTokenSilently` with `api.ts` (`apiFetch`), alongside the local `dev_bypass` staff switcher (`brooks@ceptionlabs.ai`, `ops@ceptionlabs.ai`, or signed-out state).
  - Add header **Staff / Dev Switcher** in `services/backoffice/code/src/App.tsx` showing the signed-in staff email, auth mode badge, staff persona switcher (in `dev_bypass`), and **Sign Out** button.
  - Add API helpers `createTenant`, `fetchSignupSettings`, and `updateSignupSettings` in `services/backoffice/code/src/lib/api.ts`.
- **`services/backoffice/code/src/tabs/tenants-tab.tsx` (modify):**
  - Add **Create Tenant (Early Access)** panel / modal with `name`, `slug` (auto-slugified from `name` until edited), `initial_tokens` (pre-filled from `signupSettings.default_starter_tokens`), optional `admin_email`, and mandatory `reason`.
  - Add **Onboarding & Starter Credit Settings** bar allowing staff to view and update `default_starter_tokens` and `allow_self_signup` (`Early Access — Self-Signup Disabled` vs. `Self-Signup Enabled`) with a mandatory `reason`.

---

## Patterns Followed

- **Database isolation & `SECURITY DEFINER` boundaries:** Mirrors `002_rls_lookups.sql` and `012_backoffice_functions.sql` — all tenant tables enforce `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` on `current_tenant_id()`, and cross-tenant/pre-RLS operations use narrowly scoped `SECURITY DEFINER` functions with `SET search_path = public`.
- **Host-side idempotent provider setup script:** `scripts/setup_auth0.py` mirrors `scripts/setup_stripe_sandbox.py` (stdlib `urllib.request`, Dashlane secret resolution via `devops/resolve_secrets.sh`, non-secret JSON output).
- **Official `@auth0/auth0-react` SDK in both SPAs:** Both `services/ui` and `services/backoffice` use `@auth0/auth0-react` (`^2.32.0`) for standard Auth0 Universal Login, silent token renewal, and Organization/invitation parameter handling in `auth0` mode, while bypassing Auth0 network calls in `dev_bypass` mode.
- **UI styling:** Uses existing shadcn/Tailwind semantic tokens (`bg-background`, `bg-card`, `text-foreground`, `text-muted-foreground`, `border-border`) in `services/ui` and existing `primitives.tsx` components in `services/backoffice`.

---

## What This Alters in `./docs/`

In the final documentation synchronization step, we will update:
- `docs/prd/prd.md` — Document EA tenant provisioning, configurable starter token grant (`default_starter_tokens`), `allow_self_signup` toggle, `Users & Access` invitations/member directory, and self-service Enterprise SSO.
- `docs/architecture/auth.md` — Document `scripts/setup_auth0.py`, `Auth0IdentityProvider.resolve()`, automatic invitation claiming, `idp_group_name` claim reconciliation, last-admin lockout protection, user removal revocation cascade, self-service Enterprise SSO connections, `aiorg-prod-security-audit` logger, and the SPA `dev_bypass` User/Dev Switcher.
- `docs/architecture/api_contract.md` — Document `/v1/auth/config`, `/v1/auth/me`, `/v1/auth/dev-personas`, `/v1/onboarding/tenant`, `/v1/rbac/users`, `/v1/rbac/invitations`, `/v1/rbac/sso-connections`, `/v1/backoffice/tenants` (`POST`), and `/v1/backoffice/signup-settings` (`GET`, `PATCH`).
- `docs/architecture/data_architecture.md` & `docs/architecture/data_dictionary.md` — Document `013_auth0_and_tenant_onboarding.sql` (`tenants.auth0_org_id`, `platform_billing_settings.default_starter_tokens` & `allow_self_signup`, `tenant_users`, `tenant_invitations`, `tenant_sso_connections`, and `SECURITY DEFINER` functions).
- `docs/devops_plan.md` — Update §10 (Auth0 setup & Enterprise SSO) and §13.1.1 (`aiorg-prod-security-audit` structured logging).
- `docs/decisions.md` — Record the settled Auth0, EA onboarding, clean starter graph, and self-service Enterprise SSO architectural decisions.

---

## Open Questions

None — all product and architectural questions were resolved in `prd.md` (§10) and recorded in `decision_log.md`.
