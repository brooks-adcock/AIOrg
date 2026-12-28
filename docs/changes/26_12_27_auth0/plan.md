# Plan — `26_12_27_auth0`

**Goal:** Implement production Auth0 authentication (`AUTH_MODE=auth0`) with JWKS `RS256` verification, Auth0 Organization tenant resolution, IdP group claim synchronization, structured security audit logging (`aiorg-prod-security-audit`), a one-time idempotent Auth0 setup script (`scripts/setup_auth0.py`), Early Access (EA) tenant provisioning + configurable `default_starter_tokens` + post-EA `allow_self_signup` toggle in `services/backoffice` (backed by declarative starter graph blueprints under `services/api/code/aiorg/blueprints/`), customer `Users & Access` user invitations/member management + self-service Enterprise SSO (SAML/OIDC) connection management, and a zero-click local login experience (`AUTH_MODE=dev_bypass`) with a header User/Dev Switcher across `services/ui` and `services/backoffice`.

**Delegation Rule (Hard Invariant):** Implementation steps (`Impl Delegee`) and test steps (`Test Delegee`) are strictly separated. An implementation delegee **never** writes or edits test files; a separate test delegee writes tests directly from the spec and contract to objectively verify each phase before dependent work builds on it.

---

## Phase 1 — Database Schema, One-Time Auth0 Bootstrap & Core Auth0 / Security Audit Primitives

### Step 1A (Impl Delegee) — Database Migration (`013_auth0_and_tenant_onboarding.sql`), Dependencies & Env Wiring
**What:**
1. Create `services/db/migrations/013_auth0_and_tenant_onboarding.sql` and wire it into `services/db/Dockerfile.dev`:
   - Add `auth0_org_id text unique` on `tenants` (with partial index `idx_tenants_auth0_org_id on tenants (auth0_org_id) where auth0_org_id is not null`).
   - Add `default_starter_tokens numeric(18, 2) not null default 1000000.00 check (default_starter_tokens >= 0)` and `allow_self_signup boolean not null default false` on `platform_billing_settings`.
   - Create tenant-scoped tables `tenant_users`, `tenant_invitations`, and `tenant_sso_connections` with `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` (`tenant_isolation` policy on `current_tenant_id()`) and `SELECT, INSERT, UPDATE, DELETE` granted to `app_user`.
   - Create `SECURITY DEFINER` (`SET search_path = public`) functions granted to `app_user` (querying `platform_billing_settings where id = true`):
     - `resolve_tenant_by_auth0_org_id(p_auth0_org_id text) returns table(id uuid, slug text, name text, status text)`
     - `set_tenant_auth0_org_id(p_tenant_id uuid, p_auth0_org_id text) returns void`
     - `get_public_signup_settings() returns table(allow_self_signup boolean, default_starter_tokens numeric(18, 2))`
     - `backoffice_get_signup_settings() returns table(default_starter_tokens numeric(18, 2), allow_self_signup boolean, updated_by text, updated_at timestamptz)`
     - `backoffice_update_signup_settings(p_default_starter_tokens numeric(18, 2), p_allow_self_signup boolean, p_staff_email text) returns table(default_starter_tokens numeric(18, 2), allow_self_signup boolean, updated_by text, updated_at timestamptz)` (updating `platform_billing_settings where id = true`; audit logging is recorded via `backoffice.record_audit_event`)
     - `backoffice_create_tenant(p_id uuid, p_slug text, p_name text, p_auth0_org_id text) returns table(id uuid, slug text, name text, status text, auth0_org_id text, token_balance numeric(18, 2), created_at timestamptz)` (inserting the active `tenants` row with `token_balance = 0`; audit logging is recorded via `backoffice.record_audit_event`)
     - `create_self_serve_tenant(p_id uuid, p_slug text, p_name text, p_auth0_org_id text) returns table(id uuid, slug text, name text, status text, auth0_org_id text, token_balance numeric(18, 2), created_at timestamptz)` (enforcing `platform_billing_settings.allow_self_signup = true` where `id = true`, raising `self_signup_disabled` otherwise, and inserting the active `tenants` row with `token_balance = 0`)
     - `grant_tenant_starter_tokens(p_tenant_id uuid, p_amount_tokens numeric(18, 2), p_ledger_entry_id uuid, p_actor_id text, p_description text) returns table(token_balance numeric(18, 2), ledger_entry_id uuid)` (setting `tenants.token_balance = round(coalesce(p_amount_tokens, 0), 2)` and inserting the single `'seed_grant'` row in `billing_ledger_entries` when `p_amount_tokens > 0` after `materialize_starter_graph` has wiped bootstrap usage rows)
     - Update `backoffice_list_tenants()`, `backoffice_get_tenant_detail(p_tenant_id uuid)`, and `backoffice_mark_tenant_purged(p_tenant_id uuid)` so `auth0_org_id` is included in tenant list/detail metadata and `backoffice_mark_tenant_purged` deletes `tenant_sso_connections`, `tenant_invitations`, and `tenant_users` rows for `p_tenant_id` and clears `auth0_org_id = null` on the tombstoned `tenants` row.
2. Add `PyJWT[crypto]==2.10.1` to `services/api/requirements.txt`.
3. Update `devops/local/.env`, `devops/prod/.env`, and `services/docker-compose.dev.yml` to declare and pass through `AUTH0_DOMAIN`, `AUTH0_AUDIENCE`, `AUTH0_CLIENT_ID`, `AUTH0_MGMT_CLIENT_ID`, `AUTH0_MGMT_CLIENT_SECRET`, `BACKOFFICE_AUTH0_DOMAIN`, `BACKOFFICE_AUTH0_AUDIENCE`, `BACKOFFICE_AUTH0_CLIENT_ID`, `VITE_AUTH_MODE`, `VITE_AUTH0_DOMAIN`, `VITE_AUTH0_CLIENT_ID`, `VITE_AUTH0_AUDIENCE`, `VITE_BACKOFFICE_AUTH_MODE`, `VITE_BACKOFFICE_AUTH0_DOMAIN`, `VITE_BACKOFFICE_AUTH0_CLIENT_ID`, and `VITE_BACKOFFICE_AUTH0_AUDIENCE` while keeping `AUTH_MODE=dev_bypass` and `BACKOFFICE_AUTH_MODE=dev_bypass` in `devops/local/.env` (`auth0` in `devops/prod/.env`).
**Why:** Establishes the RLS-isolated database tables, cross-tenant `SECURITY DEFINER` primitives, `PyJWT[crypto]` dependency, and environment wiring required by all downstream Auth0, onboarding, and RBAC slices (`AC2`, `AC4`, `AC5`, `AC6`, `AC7`, `AC8`, `AC9`).
**Files:**
- `services/db/migrations/013_auth0_and_tenant_onboarding.sql` (create)
- `services/db/Dockerfile.dev` (modify)
- `services/api/requirements.txt` (modify)
- `devops/local/.env` (modify)
- `devops/prod/.env` (modify)
- `services/docker-compose.dev.yml` (modify)
**Test criteria:** `013_auth0_and_tenant_onboarding.sql` applies cleanly on Postgres startup; `\d tenant_users`, `\d tenant_invitations`, and `\d tenant_sso_connections` show `ROW LEVEL SECURITY` enabled and forced; `python3 -c "import jwt; from jwt import PyJWKClient"` succeeds inside the `api` container. Do not write test files in this step.
**Depends on:** —
**Status:** ⬜

### Step 1B (Impl Delegee) — One-Time Auth0 Tenant Setup Script (`scripts/setup_auth0.py`), Management API Client (`aiorg/auth0_mgmt.py`) & Security Audit Logger (`aiorg/security_audit.py`)
**What:**
1. Create `services/api/code/aiorg/security_audit.py`:
   - Configure dedicated logger `logging.getLogger("aiorg.security_audit")` emitting structured JSON lines (`log_group = "aiorg-prod-security-audit"`, `timestamp`, `event_type`, `tenant_id`, `actor_id`, `ip_address`, `outcome`, `detail`) with automatic redaction of sensitive keys (`secret`, `token`, `password`, `client_secret`, `private_key`, `authorization`).
   - Provide `emit_security_audit(event_type: str, *, tenant_id: UUID | str | None = None, actor_id: str | None = None, ip_address: str | None = None, outcome: str = "success", detail: dict[str, Any] | None = None) -> dict[str, Any]`.
2. Create `services/api/code/aiorg/auth0_mgmt.py`:
   - Implement `httpx`-based Auth0 Management API client with in-memory M2M token caching (`get_mgmt_access_token()`) against `https://{AUTH0_DOMAIN}/oauth/token` (`audience = f"https://{AUTH0_DOMAIN}/api/v2/"`).
   - Implement `ensure_organization` (creating the Organization and enabling `Username-Password-Authentication` on it via `/api/v2/organizations/{id}/enabled_connections`), `delete_organization`, `add_organization_members` (`POST /api/v2/organizations/{id}/members`), `sync_self_signup_policy` (toggling `options.disable_signup` on `Username-Password-Authentication` and `organization_usage = "allow"` vs. `"require"` on the Customer SPA client), `create_organization_invitation`, `revoke_organization_invitation`, `remove_organization_member`, `create_enterprise_sso_connection` (supporting both direct IdP config and Auth0 self-service SSO ticket generation), `update_enterprise_sso_connection`, and `delete_enterprise_sso_connection`.
   - When `AUTH0_MGMT_CLIENT_ID` / `AUTH0_MGMT_CLIENT_SECRET` are unset or `dl://` placeholders in local dev/tests, deterministically return synthetic local IDs (`org_local_<slug>`, `inv_local_<uuid>`, `con_local_<uuid>`, and local invite/ticket URLs) so offline local dev and automated tests run without external Auth0 network calls.
3. Create `scripts/setup_auth0.py` (modeled on `scripts/setup_stripe_sandbox.py`, executable via `eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_auth0.py`):
   - Uses stdlib `urllib.request`, `json`, `os`, `sys`.
   - Validates `AUTH0_DOMAIN`, `AUTH0_MGMT_CLIENT_ID`, and `AUTH0_MGMT_CLIENT_SECRET` (failing with an actionable message if missing or unresolved `dl://`).
   - Idempotently creates or updates:
     - Resource Server `AIOrg Customer API` (`identifier = "https://api.aiorg.ceptionlabs.ai"`, `signing_alg = "RS256"`, `allow_offline_access = true`)
     - Resource Server `AIOrg Backoffice API` (`identifier = "aiorg-backoffice"`, `signing_alg = "RS256"`, `allow_offline_access = true`)
     - SPA Client `AIOrg Customer Web` (`app_type = "spa"`, `token_endpoint_auth_method = "none"`, `initiate_login_uri = "https://app.aiorg.ceptionlabs.ai"`, callbacks/origins/logout URLs for `https://app.aiorg.ceptionlabs.ai`, `http://localhost:3000`, `http://127.0.0.1:3000`, `organization_usage = "require"`, `organization_require_behavior = "pre_login_prompt"`)
     - SPA Client `AIOrg Backoffice Web` (`app_type = "spa"`, `token_endpoint_auth_method = "none"`, `initiate_login_uri = "https://backoffice.aiorg.ceptionlabs.ai"`, callbacks/origins/logout URLs for `https://backoffice.aiorg.ceptionlabs.ai`, `http://localhost:3002`, `http://127.0.0.1:3002`)
     - Post-Login Action `aiorg-enrich-token-claims` (deployed and bound to `post-login`) setting namespaced custom claims `https://aiorg.ceptionlabs.ai/email`, `https://aiorg.ceptionlabs.ai/email_verified`, `https://aiorg.ceptionlabs.ai/name`, and `https://aiorg.ceptionlabs.ai/groups` on access tokens (while `sub` and `org_id` are stamped natively by Auth0)
     - Database connection `Username-Password-Authentication` with `options.disable_signup = true` (Early Access signup policy) enabled on the SPAs and `dogfood` Organization
     - Starter Auth0 Organization `dogfood` (`display_name = "AIOrg Dogfood"`, with `Username-Password-Authentication` enabled on the Organization), updating `tenants.auth0_org_id` for `slug = 'dogfood'` when Postgres is reachable
   - Prints a single JSON summary to stdout without printing any secrets.
**Why:** Satisfies `AC1`, `AC9`, and the Auth0 Management API integration required by `AC4`, `AC5`, `AC6`, `AC7`, and `AC8`.
**Files:**
- `services/api/code/aiorg/security_audit.py` (create)
- `services/api/code/aiorg/auth0_mgmt.py` (create)
- `scripts/setup_auth0.py` (create)
**Test criteria:** `python3 scripts/setup_auth0.py` exits non-zero with a clear actionable message when `AUTH0_MGMT_CLIENT_SECRET` is unset or `dl://...`; `auth0_mgmt` and `security_audit` import cleanly in `services/api`. Do not write test files in this step.
**Depends on:** Step 1A
**Status:** ⬜

### Step 1C (Test Delegee) — Unit & Integration Tests for Schema, RLS, `setup_auth0.py`, `auth0_mgmt.py` & `security_audit.py`
**What:**
Write spec-driven unit and database integration tests in `services/api/code/tests/test_auth0_setup_and_mgmt.py` covering:
- RLS tenant isolation on `tenant_users`, `tenant_invitations`, and `tenant_sso_connections` (tenant A cannot read/modify tenant B rows).
- `SECURITY DEFINER` functions (`resolve_tenant_by_auth0_org_id`, `get_public_signup_settings`, `backoffice_get_signup_settings`, `backoffice_update_signup_settings`, `backoffice_create_tenant`, `create_self_serve_tenant` when `allow_self_signup` is `false` vs. `true`, `grant_tenant_starter_tokens`, and `backoffice_mark_tenant_purged`).
- `scripts/setup_auth0.py` idempotency (create-when-missing and update-when-existing against a mocked Auth0 Management API handler, verifying no duplicate resources are created and no secrets appear in stdout).
- `aiorg/auth0_mgmt.py` M2M token caching, live HTTP request payloads against a mocked `httpx` transport, and deterministic local fallback when credentials are unset.
- `aiorg/security_audit.py` structured JSON output and automatic secret redaction.
**Why:** Objectively verifies Step 1A and Step 1B against `AC1`, `AC4`, `AC5`, `AC6`, `AC7`, `AC8`, and `AC9`.
**Files:**
- `services/api/code/tests/test_auth0_setup_and_mgmt.py` (create)
**Test criteria:** `pytest services/api/code/tests/test_auth0_setup_and_mgmt.py` passes with zero regressions.
**Depends on:** Step 1B
**Status:** ⬜

---

## Phase 2 — Runtime Auth0 JWT Verification (`AUTH_MODE=auth0`), Directory Sync & Security Audit Wiring

### Step 2A (Impl Delegee) — `Auth0IdentityProvider.resolve()`, `/v1/auth/*` Endpoints & Security Audit Instrumentation
**What:**
1. Update `services/api/code/aiorg/auth.py`:
   - Keep all existing `AuthContext` fields (`tenant_id`, `actor_id`, `tenant_slug`, `mode`, `group_ids`, `group_slugs`, `is_admin`, `can_manage_secrets`, `token_scope`, `auth_channel`) and add `email: str | None = None`, `display_name: str | None = None`, and `@property def is_tenant_admin(self) -> bool: return self.is_admin`.
   - In `DevBypassIdentityProvider.resolve()`:
     - Extract optional `X-Dev-Email` and `X-Dev-Name` (defaulting to `actor_id if "@" in actor_id else f"{actor_id}@{resolved_slug}.local"` and `actor_id`).
     - Upsert `tenant_users` (`user_id = actor_id`, `email`, `display_name`, `last_seen_at = now()`; reject with `403` if `tenant_users.status == 'suspended'`).
     - Auto-claim any pending `tenant_invitations` matching `lower(email)` (`status = 'pending' and expires_at > now()`) before resolving group membership by inserting `(tenant_id, group_id, actor_id)` into `rbac_group_members on conflict do nothing` and marking the invitation `accepted`.
   - Implement `Auth0IdentityProvider.resolve()`:
     - Require `Authorization: Bearer <jwt>` (non-`aiorg_pat_*` / non-`aiorg_mcp_*` tokens, which are resolved by `_resolve_aiorg_bearer` in `get_auth_context`).
     - Verify `RS256` signature via cached `PyJWKClient(f"https://{domain}/.well-known/jwks.json")`, verifying `iss` (`https://{domain}/`), `aud` (`AUTH0_AUDIENCE`), and `exp`. Emit `emit_security_audit("auth.jwt_invalid", outcome="denied", ...)` and raise `401 Unauthorized` on invalid/expired/wrong-audience/wrong-issuer tokens.
     - Extract `sub` (`actor_id`), `email` (`email` or `https://aiorg.ceptionlabs.ai/email`), `display_name` (`name` or `https://aiorg.ceptionlabs.ai/name`), `org_id` (`org_id` or `https://aiorg.ceptionlabs.ai/org_id`), and IdP groups (`https://aiorg.ceptionlabs.ai/groups` or `groups` claim).
     - Keep `get_auth_context` strictly tenant-scoped: resolve tenant via `resolve_tenant_by_auth0_org_id(org_id)` and reject missing/unknown `org_id` with `403 Forbidden` + `emit_security_audit("auth.tenant_unresolved", outcome="denied", ...)`. Provide a dedicated `get_onboarding_principal` (and `get_me_context`) dependency in `auth.py` used only by `POST /v1/onboarding/tenant` and `GET /v1/auth/me` so a valid JWT without an `org_id` claim can inspect `/v1/auth/me` or create a self-serve tenant without weakening `get_auth_context` on tenant-scoped `/v1/*` routes.
     - Reject suspended/flagged tenants (`tenant["status"] != "active"`) with `403 Forbidden ("tenant is suspended")` and `emit_security_audit("auth.tenant_suspended", outcome="denied", ...)`.
     - Under `db.connect(tenant_id=tenant_id)`:
       - Upsert `tenant_users` (rejecting suspended users with `403`; also check `tenant_users.status != 'suspended'` in `_resolve_aiorg_bearer`).
       - Auto-claim matching pending `tenant_invitations` by verified `email` into `rbac_group_members` and emit `emit_security_audit("rbac.invitation.accepted", ...)`.
       - When an explicit IdP `groups` claim list is present on the token, reconcile `rbac_group_members` for `rbac_groups` where `nullif(trim(idp_group_name), '') is not null`: insert membership for groups whose `idp_group_name` is in the claim list, and remove membership from `nullif(trim(idp_group_name), '') is not null` groups not in the claim list (never touching groups where `nullif(trim(idp_group_name), '') is null`).
       - Load effective `group_ids`, `group_slugs`, `is_admin`, and `can_manage_secrets` via `_membership_group_rows`, `_rows_to_groups`, and `_permissions_from_group_rows`, and return `AuthContext`.
2. Create `services/api/code/handlers/auth.py` and mount it in `services/api/code/app.py` (also adding `https://app.aiorg.ceptionlabs.ai` and `https://aiorg.ceptionlabs.ai` to `CORSMiddleware` `allow_origins` in `app.py`):
   - `GET /v1/auth/config` (unauthenticated): returns `auth_mode`, `auth0_domain`, `auth0_client_id`, `auth0_audience`, `allow_self_signup`, `default_starter_tokens`.
   - `GET /v1/auth/me` (authenticated via `get_me_context`): returns `actor_id`, `user_id`, `email`, `display_name`, `tenant_id`, `tenant_slug`, `is_admin`, `is_tenant_admin`, `can_manage_secrets`, `groups`, `group_slugs`, `swimlane_permissions`, `department_permissions`, `auth_mode`.
   - `GET /v1/auth/dev-personas` (returns `404` unless `auth_mode() == "dev_bypass"`): returns active tenants (`id`, `slug`, `name`, `token_balance`) and standard dev personas (`dev-admin`, `alice@dogfood.local`, `bob@dogfood.local`, `carol@dogfood.local`) plus the active tenant's RBAC groups.
3. Wire `emit_security_audit` into:
   - `services/api/code/aiorg/backoffice_auth.py` (`backoffice.auth.success` / `backoffice.auth.denied`)
   - `services/api/code/aiorg/secrets.py` & `services/api/code/handlers/secrets.py` (`secrets.created`, `secrets.updated`, `secrets.deleted`, keeping `actor_id: str | None = None` optional in `secrets.py` so existing `test_secrets.py` calls remain compatible)
   - `services/api/code/aiorg/access_tokens.py` (`access_token.pat.created`, `access_token.pat.revoked`, `access_token.oauth.authorized`, `access_token.oauth.revoked`, `access_token.verify.denied`)
**Why:** Satisfies `AC2`, `AC3`, `AC6` (invitation auto-claiming on first login), `AC7` (`idp_group_name` claim reconciliation), and `AC9` (security audit logging).
**Files:**
- `services/api/code/aiorg/auth.py` (modify)
- `services/api/code/handlers/auth.py` (create)
- `services/api/code/app.py` (modify)
- `services/api/code/aiorg/backoffice_auth.py` (modify)
- `services/api/code/aiorg/secrets.py` (modify)
- `services/api/code/handlers/secrets.py` (modify)
- `services/api/code/aiorg/access_tokens.py` (modify)
**Test criteria:** `GET /v1/auth/config`, `GET /v1/auth/me`, and `GET /v1/auth/dev-personas` respond with `200 OK` in `dev_bypass` mode; existing `pytest services/api/code/tests/test_mcp_and_api_auth.py` and `test_secrets.py` pass without regressions. Do not write test files in this step.
**Depends on:** Step 1C
**Status:** ⬜

### Step 2B (Test Delegee) — Spec-Driven Tests for `Auth0IdentityProvider`, Invitation Auto-Claiming, IdP Group Sync & Security Audit Events
**What:**
Write spec-driven tests in `services/api/code/tests/test_auth0_jwt_and_audit.py` using generated RSA keypairs (`cryptography`) and a local/mocked JWKS responder to verify:
- Valid `RS256` JWT with matching `iss`, `aud`, `exp`, `sub`, `email`, and `org_id` resolves the tenant via `resolve_tenant_by_auth0_org_id`, upserts `tenant_users`, and populates `AuthContext`.
- Expired JWT, wrong `aud`, wrong `iss`, or tampered signature returns `401 Unauthorized` and emits an `aiorg-prod-security-audit` event with `outcome = "denied"`.
- Missing/unknown `org_id` on tenant-scoped `/v1/*` routes or suspended tenant (`status = 'flagged_for_deletion'`) returns `403 Forbidden` and emits a denied security audit event.
- Backoffice JWT (`aud = "aiorg-backoffice"`) presented to customer API is rejected with `401`, and customer JWT (`aud = "https://api.aiorg.ceptionlabs.ai"`) presented to `/v1/backoffice/*` is rejected with `401`/`403`.
- First login by an invited email automatically claims the pending `tenant_invitations` row, adds the user's `sub` to `rbac_group_members`, and transitions the invitation to `accepted`.
- IdP `groups` claim reconciliation adds/removes membership on `rbac_groups` where `nullif(trim(idp_group_name), '') is not null` while preserving manually managed groups where `idp_group_name` is `NULL` or `""`.
- PAT (`aiorg_pat_*`) and MCP OAuth (`aiorg_mcp_*`) bearer tokens continue to authenticate identically when `AUTH_MODE=auth0`.
- `GET /v1/auth/config`, `GET /v1/auth/me`, and `GET /v1/auth/dev-personas` (confirming `/v1/auth/dev-personas` returns `404` when `AUTH_MODE=auth0`).
**Why:** Objectively verifies Step 2A against `AC2`, `AC3`, `AC6`, `AC7`, `AC9`, and all auth invariants.
**Files:**
- `services/api/code/tests/test_auth0_jwt_and_audit.py` (create)
**Test criteria:** `pytest services/api/code/tests/test_auth0_jwt_and_audit.py services/api/code/tests/test_mcp_and_api_auth.py` passes with zero regressions.
**Depends on:** Step 2A
**Status:** ⬜

---

## Phase 3 — Declarative Starter Blueprints, Backoffice EA Tenant Enablement, Self-Signup & Customer `Users & Access` Backend

### Step 3A (Impl Delegee) — Declarative Starter Graph Blueprint (`b2b_saas_default.json`), Materializer & Backoffice EA Tenant Provisioning / Signup Settings
**What:**
1. Create `services/api/code/aiorg/blueprints/b2b_saas_default.json` and `services/api/code/aiorg/blueprints/__init__.py`:
   - `b2b_saas_default.json` declaratively defines the Clean Starter Org Graph blueprint: metadata (`slug = "b2b_saas_default"`, `name = "B2B SaaS Default"`, `description`), starter `contexts` (`path`, `node_kind`, `title`, `subtitle`, `department`, `collection_mode`, `schema_ref`, initial `markdown` for guidance/document nodes), starter `agents` (`key`, `slug`, `name`, `department`, `executor_kind`, `model`, `prompt`, `subtitle`, `template_ref`, `handler_ref`, `allow_internet_access`, `is_enabled: false` for all non-supervisor agents and `is_enabled: true` for `agent-supervisor`, `source_keys`, `output_context_keys`, `output_agent_keys`), and default `rbac_groups` (`admins`, `security-it`, and the 6 department groups with swimlane permissions).
   - `services/api/code/aiorg/blueprints/__init__.py` implements `list_blueprints()`, `load_blueprint(blueprint_slug: str = "b2b_saas_default")`, and `materialize_starter_graph(conn, *, tenant_id: UUID, tenant_slug: str, blueprint_slug: str = "b2b_saas_default", initial_admin_user_id: str | None = None) -> dict[str, Any]` reusing `seed.py` helpers (`_ensure_node_templates`, `crm.ensure_crm_collections`, `_ensure_crm_collection_canvas_metadata`, `recompute_agent_dependencies`, `_ensure_rbac_group`, `_ensure_swimlane_permissions`):
     - Ensures node templates, platform Tavus connection, starter contexts from the blueprint (empty collections — zero sample transcripts/CRM records/tickets/flags), empty CRM collections (`crm.ensure_crm_collections` + canvas metadata), starter agents & edges (all non-supervisor agents `is_enabled = False`, `Agent Supervisor` `is_enabled = True`, non-Tavus connectors unbound `connection_id = None`), tenant-unique surfaces (`pk_{tenant_slug}_inbound_sdr` and `pk_{tenant_slug}_in_app_support`), and default RBAC groups (adding `initial_admin_user_id` to `admins` when provided).
     - Wipes any bootstrap `usage_events`, `billing_ledger_entries`, and `agent_runs` generated for `tenant_id` during the starter graph commit so the tenant starts with zero usage debit before `grant_tenant_starter_tokens` credits its starter tokens.
2. Update `services/api/code/aiorg/seed.py` and `services/api/code/handlers/embed.py`:
   - Re-export `seed_tenant_starter_graph` from `aiorg.blueprints` (`materialize_starter_graph`) in `seed.py` and make `_ensure_surface` / `_ensure_in_app_support_surface` tenant-slug-aware.
   - In `services/api/code/handlers/embed.py:515` (`POST /v1/seed/dogfood`), check `X-Tenant-Slug` (if present) and reject non-`dogfood` tenants with `403 Forbidden ("dogfood seed is only allowed for the dogfood tenant")`.
3. Update `services/api/code/aiorg/backoffice.py` and `services/api/code/handlers/backoffice.py`:
   - Add `get_signup_settings()` (`GET /v1/backoffice/signup-settings`) returning `default_starter_tokens`, `allow_self_signup`, `available_blueprints` (`list_blueprints()`), `updated_by`, and `updated_at`.
   - Add `update_signup_settings()` (`PATCH /v1/backoffice/signup-settings`) with mandatory `reason`, updating `default_starter_tokens` and/or `allow_self_signup` via `backoffice_update_signup_settings`, syncing Auth0 via `auth0_mgmt.sync_self_signup_policy(allow_self_signup=...)` when `allow_self_signup` changes, recording `backoffice.record_audit_event(..., action="signup_settings.update")`, and emitting `emit_security_audit("backoffice.signup_settings.update", ...)`.
   - Add `create_tenant()` (`POST /v1/backoffice/tenants`) accepting `name`, `slug`, optional `initial_tokens` (defaulting to `default_starter_tokens`), optional `admin_email`, optional `blueprint_slug` (default `"b2b_saas_default"`), and mandatory `reason`:
     - Validates `slug`, `name`, `blueprint_slug`, and `reason`.
     - Provisions the Auth0 Organization via `auth0_mgmt.ensure_organization(slug=slug, display_name=name)`.
     - Calls `backoffice_create_tenant(...)` to create the active tenant row (`token_balance = 0`).
     - Under `db.connect(tenant_id=tenant_id)`, runs `materialize_starter_graph(conn, tenant_id=tenant_id, tenant_slug=slug, blueprint_slug=blueprint_slug, initial_admin_user_id="dev-admin")`, calls `grant_tenant_starter_tokens` once to set `tenants.token_balance = initial_tokens` and insert the single `'seed_grant'` ledger row (when `initial_tokens > 0`), and if `admin_email` is provided, creates an initial `tenant_invitations` row assigned to `admins` via `auth0_mgmt.create_organization_invitation(...)`.
     - Records `backoffice.record_audit_event(..., action="tenant.create")` and emits `emit_security_audit("backoffice.tenant.create", ...)`.
   - Update `purge_tenant()` (`POST /v1/backoffice/tenants/{tenant_id}/purge`) in `services/api/code/aiorg/backoffice.py` to best-effort call `auth0_mgmt.delete_organization(auth0_org_id)` when the purged tenant had a non-null `auth0_org_id`, and emit `emit_security_audit` across `flag_tenant_for_deletion`, `restore_tenant`, `purge_tenant`, `adjust_tenant_tokens`, `update_global_margin`, and `update_tenant_margin`.
**Why:** Satisfies `AC4`, `AC5`, `AC8`, and `AC9`.
**Files:**
- `services/api/code/aiorg/blueprints/b2b_saas_default.json` (create)
- `services/api/code/aiorg/blueprints/__init__.py` (create)
- `services/api/code/aiorg/seed.py` (modify)
- `services/api/code/handlers/embed.py` (modify)
- `services/api/code/aiorg/backoffice.py` (modify)
- `services/api/code/handlers/backoffice.py` (modify)
**Test criteria:** `POST /v1/backoffice/tenants`, `GET /v1/backoffice/signup-settings`, and `PATCH /v1/backoffice/signup-settings` work against local Postgres; a newly created tenant has `token_balance == initial_tokens`, 1 `seed_grant` ledger entry, 0 `usage_events`, empty collections, and only `agent-supervisor` enabled. Do not write test files in this step.
**Depends on:** Step 2B
**Status:** ⬜

### Step 3B (Impl Delegee) — Customer `Users & Access` Directory, Invitations, Last-Admin Lockout Protection, Self-Service Enterprise SSO & Self-Serve Onboarding (`POST /v1/onboarding/tenant`)
**What:**
Update `services/api/code/aiorg/nodes.py` and `services/api/code/handlers/nodes.py` (and `handlers/auth.py` `GET /v1/auth/config` to include `available_blueprints`):
1. **Self-Serve Onboarding (`POST /v1/onboarding/tenant`, authenticated via `get_onboarding_principal`):**
   - Checks `get_public_signup_settings()`; when `allow_self_signup` is `false`, raises `403 Forbidden ("Self-service signup is disabled during Early Access")`.
   - When `allow_self_signup` is `true`, validates `name`, `slug`, and optional `blueprint_slug` (`"b2b_saas_default"`), creates the Auth0 Organization via `auth0_mgmt.ensure_organization` and adds `principal.actor_id` to the Auth0 Organization via `auth0_mgmt.add_organization_members(auth0_org_id=auth0_org_id, user_ids=[principal.actor_id])`, calls `create_self_serve_tenant(...)`, materializes the starter graph with `initial_admin_user_id=principal.actor_id`, calls `grant_tenant_starter_tokens` for `default_starter_tokens`, upserts the caller into `tenant_users`, emits `emit_security_audit("tenant.self_signup.created", ...)`, and returns the created tenant (including `auth0_org_id`).
2. **Team Member Directory & Removal (`GET /v1/rbac/users`, `DELETE /v1/rbac/users/{user_id}`):**
   - `GET /v1/rbac/users`: lists all tenant users (merging `tenant_users` and `rbac_group_members`) with `user_id`, `email`, `display_name`, `status`, `groups` (`[{id, slug, name, is_tenant_admin}]`), and `last_seen_at` (also enriching `get_rbac_me` with `user_id`, `email`, `display_name`, and `auth_mode`).
   - `DELETE /v1/rbac/users/{user_id}` (requires `auth.is_admin`):
     - Enforces **last-admin lockout protection**: if `user_id` is the sole remaining user across all `is_tenant_admin = true` groups in the tenant, raises `ValueError("Cannot remove the last tenant administrator")` → `400 Bad Request`.
     - Calls `auth0_mgmt.remove_organization_member` (when `tenants.auth0_org_id` is set).
     - Deletes the user's rows from `rbac_group_members` and `tenant_users`.
     - Revokes all active `mcp_oauth_grants` (`set revoked_at = now() where tenant_id = %s and user_id = %s and revoked_at is null`) and `api_keys` (`set revoked_at = now() where tenant_id = %s and user_id = %s and revoked_at is null`) for that user in the tenant.
     - Emits `emit_security_audit("rbac.user.removed", ...)`.
3. **Last-Admin Lockout Guard & Nullable `idp_group_name` Normalization on `create_rbac_group`, `PATCH /v1/rbac/groups/{group_id}` & `DELETE /v1/rbac/groups/{group_id}`:**
   - Normalize `idp_group_name = (str(raw).strip() or None) if raw is not None else None` in `create_rbac_group` and `patch_rbac_group`, and allow `PATCH` to set `idp_group_name = NULL` when cleared.
   - Before updating `members` or `is_tenant_admin` on a group (or deleting a group), verifies at least one user will remain in an `is_tenant_admin = true` group for the tenant; otherwise raises `ValueError("Cannot remove the last tenant administrator")` → `400 Bad Request`.
   - Emit `emit_security_audit` on RBAC group create/update/delete and on agent secret attachment (`secrets.attached` when `connection_id` is bound).
4. **User Invitations (`GET /v1/rbac/invitations`, `POST /v1/rbac/invitations`, `DELETE /v1/rbac/invitations/{invitation_id}`):**
   - `GET /v1/rbac/invitations`: lists invitations for the tenant with resolved group names/slugs.
   - `POST /v1/rbac/invitations` (requires `auth.is_admin`): validates `email` and `group_ids`, calls `auth0_mgmt.create_organization_invitation`, inserts into `tenant_invitations`, and emits `emit_security_audit("rbac.invitation.created", ...)`.
   - `DELETE /v1/rbac/invitations/{invitation_id}` (requires `auth.is_admin`): marks `status = 'revoked'`, calls `auth0_mgmt.revoke_organization_invitation`, and emits `emit_security_audit("rbac.invitation.revoked", ...)`.
5. **Self-Service Enterprise SSO Connections (`GET /v1/rbac/sso-connections`, `POST /v1/rbac/sso-connections`, `PATCH /v1/rbac/sso-connections/{connection_id}`, `DELETE /v1/rbac/sso-connections/{connection_id}`):**
   - `GET /v1/rbac/sso-connections`: lists tenant SSO connections.
   - `POST /v1/rbac/sso-connections` (requires `auth.is_admin`): validates `display_name`, `name`, `strategy in ('oidc', 'samlp', 'waad', 'google-apps', 'okta')`, `domains`, `show_as_button`, `assign_membership_on_login`, and optional `options`, calls `auth0_mgmt.create_enterprise_sso_connection`, inserts into `tenant_sso_connections` (including self-service `ticket_url` and `ticket_expires_at`), and emits `emit_security_audit("rbac.sso_connection.created", ...)`.
   - `PATCH /v1/rbac/sso-connections/{connection_id}` (requires `auth.is_admin`): updates connection domains/flags/status in `auth0_mgmt` and `tenant_sso_connections`, emitting `emit_security_audit("rbac.sso_connection.updated", ...)`.
   - `DELETE /v1/rbac/sso-connections/{connection_id}` (requires `auth.is_admin`): deletes connection in `auth0_mgmt` and `tenant_sso_connections`, emitting `emit_security_audit("rbac.sso_connection.deleted", ...)`.
**Why:** Satisfies `AC5`, `AC6`, `AC7`, and `AC9`.
**Files:**
- `services/api/code/aiorg/nodes.py` (modify)
- `services/api/code/handlers/nodes.py` (modify)
- `services/api/code/handlers/auth.py` (modify)
**Test criteria:** `/v1/rbac/users`, `/v1/rbac/invitations`, `/v1/rbac/sso-connections`, and `/v1/onboarding/tenant` respond as specified; existing `pytest services/api/code/tests/test_nodes.py` passes with zero regressions. Do not write test files in this step.
**Depends on:** Step 3A
**Status:** ⬜

### Step 3C (Test Delegee) — Spec-Driven Tests for Blueprint Materializer, Backoffice EA Tenant Provisioning, Self-Signup Toggle, Invitations, Lockout Protection & Enterprise SSO
**What:**
Write spec-driven tests in `services/api/code/tests/test_onboarding_and_rbac_directory.py` and extend `services/api/code/tests/test_backoffice.py` covering:
- `POST /v1/backoffice/tenants` provisions a new tenant with `auth0_org_id`, materializes `b2b_saas_default` Clean Starter Org Graph (verifying empty collections, zero sample transcripts/CRM deals/bugs, only `agent-supervisor` enabled, tenant-scoped surface keys), wipes bootstrap usage rows, credits `initial_tokens` (and defaults to `default_starter_tokens` when omitted) via `seed_grant` in `billing_ledger_entries`, creates the initial admin invitation when `admin_email` is supplied, and records a `backoffice_audit_log` entry (rejecting missing `reason` with `422`).
- `GET/PATCH /v1/backoffice/signup-settings` updates `default_starter_tokens` and `allow_self_signup` with mandatory `reason` and records `backoffice_audit_log`.
- `POST /v1/onboarding/tenant` returns `403` when `allow_self_signup = false` and succeeds when `allow_self_signup = true`, crediting `default_starter_tokens` and adding the caller to `admins`.
- `POST /v1/seed/dogfood` returns `403` when called with a non-`dogfood` `X-Tenant-Slug`.
- `GET/POST/DELETE /v1/rbac/invitations` and `GET/DELETE /v1/rbac/users` (including non-admin `403` enforcement), plus `PATCH /v1/rbac/groups/{group_id}` normalizing empty/null `idp_group_name` to `None`.
- User removal (`DELETE /v1/rbac/users/{user_id}`) revokes all active `mcp_oauth_grants` and `api_keys` for that user in that tenant (`revoked_at IS NOT NULL`) and removes their `rbac_group_members` and `tenant_users` rows.
- Last-admin lockout protection returns `400 Bad Request` when attempting to remove the last member of `admins` via `DELETE /v1/rbac/users/{user_id}` or `PATCH /v1/rbac/groups/{group_id}` or `DELETE /v1/rbac/groups/{group_id}`.
- `GET/POST/PATCH/DELETE /v1/rbac/sso-connections` creates, updates, and deletes Enterprise SSO connections (including self-service `ticket_url`) under RLS isolation.
- `POST /v1/backoffice/tenants/{tenant_id}/purge` (`purge_tenant`) cleans up `tenant_users`, `tenant_invitations`, `tenant_sso_connections`, clears `tenants.auth0_org_id`, and invokes `auth0_mgmt.delete_organization(auth0_org_id)`.
**Why:** Objectively verifies Step 3A and Step 3B against `AC4`, `AC5`, `AC6`, `AC7`, `AC8`, and `AC9`.
**Files:**
- `services/api/code/tests/test_onboarding_and_rbac_directory.py` (create)
- `services/api/code/tests/test_backoffice.py` (modify)
**Test criteria:** `pytest services/api/code/tests/test_onboarding_and_rbac_directory.py services/api/code/tests/test_backoffice.py services/api/code/tests/test_seed.py services/api/code/tests/test_nodes.py` passes with zero regressions.
**Depends on:** Step 3B
**Status:** ⬜

---

## Phase 4 — Customer SPA (`services/ui`) & Backoffice SPA (`services/backoffice`) Auth, Dev Persona Switcher & Admin Surfaces

### Step 4A (Impl Delegee) — Customer SPA (`services/ui`) Auth Provider, Header User/Dev Switcher, Dogfood Auto-Seed Guard & `Users & Access` Invitations/Members/Enterprise SSO UI
**What:**
1. Add `@auth0/auth0-react` (`^2.32.0`) to `services/ui/code/package.json` (`package-lock.json`), create `services/ui/code/src/lib/auth.tsx`, and wire it into `services/ui/code/src/components/providers.tsx` and `services/ui/code/src/App.tsx`:
   - Implement `AuthProvider` and `useAuth()` supporting both `dev_bypass` and `auth0` modes (configured via `VITE_AUTH_MODE` and `/v1/auth/config`), wrapping with `@auth0/auth0-react`'s `Auth0Provider` in `auth0` mode.
   - Install an idempotent `window.fetch` wrapper for requests targeting `apiBase`:
     - In `dev_bypass` mode: defaults to auto-logged-in `dev-admin` on `dogfood`. When the user selects a persona or tenant in the Header Dev Switcher (persisted in `localStorage` under `aiorg.dev_auth`), attaches `X-Tenant-Slug`, `X-Dev-User-Id`, `X-Dev-Group-Slug`, and `X-Dev-Email` (omitting them on the unmodified default `dogfood`/`dev-admin` state so Playwright `page.route` header overrides in existing E2E specs work without header-case collisions).
     - In `auth0` mode: uses `@auth0/auth0-react` (`Auth0Provider`, `useAuth0`, `loginWithRedirect`, `getAccessTokenSilently`, `logout`), forwards `?invitation=<ticket>&organization=<org_id>` query params to `loginWithRedirect({ authorizationParams: { invitation, organization } })` for standard Auth0 Organization invitation acceptance, preserves `?oauth_authorize=1` query params across `appState.returnTo` for `OAuthConsentDialog`, and attaches `Authorization: Bearer <access_token>` (via `getAccessTokenSilently()`) and `X-Tenant-Slug` to all `apiBase` requests.
   - When signed out in `dev_bypass` mode, renders a clean local Sign-In card with one-click persona buttons (`Sign in as Admin (dev-admin)`, `Sign in as Sales (alice@dogfood.local)`, `Sign in as Engineering (bob@dogfood.local)`).
   - When switching persona or tenant in `AuthProvider`, invalidates all TanStack Query caches (`queryClient.invalidateQueries()`), refreshes `/v1/rbac/me` + `/v1/auth/me` so `App.tsx` `isAdmin` and `canManageSecrets` update immediately, and closes any open node drawer on tenant switch.
   - When `allow_self_signup` is `true` and an authenticated user triggers self-serve workspace creation, provides a `New Workspace` onboarding dialog calling `POST /v1/onboarding/tenant` and re-authenticating against the returned `auth0_org_id` in `auth0` mode.
2. Update `services/ui/code/src/components/app-shell.tsx`:
   - Add a compact **User / Dev Switcher** in the header bar (`data-testid="user-dev-switcher"`):
     - Shows current actor/email, active tenant slug badge (`data-testid="active-tenant-badge"`), and role/group badge.
     - In `dev_bypass` mode: allows switching Persona (`dev-admin (Admin)`, `alice@dogfood.local (Sales)`, `bob@dogfood.local (Engineering)`, `carol@dogfood.local (Read-Only)`), switching Tenant (from `/v1/auth/dev-personas`), or clicking **Sign Out** (`data-testid="sign-out-button"`).
     - In `auth0` mode: shows user email, tenant slug, and **Sign Out**.
3. Update `services/ui/code/src/components/graph/org-graph.tsx`:
   - Only call `POST /v1/seed/dogfood` on empty-graph fallback when the active tenant slug is `'dogfood'`.
4. Update `services/ui/code/src/components/access/users-access-view.tsx`:
   - Add `idp_group_name` field (`IdP Group Claim`) to `NewGroupDialog` and `GroupCard` so admins can map Auth0/Enterprise SSO group names to RBAC groups.
   - Add **Team Members & Invitations** card (`data-testid="team-members-card"`):
     - Active members table with email, user ID, group badges, and `Remove` action (displaying server error if attempting to remove the last admin).
     - Pending invitations list with email, target groups, status, copyable invite URL, and `Revoke` action.
     - `Invite Member` dialog (`data-testid="invite-member-button"`) with email input and group checkboxes.
   - Add **Enterprise SSO Connections** card (`data-testid="enterprise-sso-card"`):
     - Connections list with display name, strategy badge (`OIDC`, `SAML`, `Okta`, `Microsoft Entra ID`, `Google Workspace`), domains, status badge (`pending_setup`, `active`, `disabled`), copyable self-service setup `ticket_url`, enable/disable toggle, and `Delete` button.
     - `Add SSO Connection` dialog (`data-testid="add-sso-connection-button"`) with `display_name`, `name`, `strategy`, comma-separated `domains`, `show_as_button`, and `assign_membership_on_login`.
**Why:** Satisfies `AC3`, `AC4`, `AC6`, and `AC7` in `services/ui`.
**Files:**
- `services/ui/code/package.json` (modify)
- `services/ui/code/package-lock.json` (modify)
- `services/ui/code/src/lib/auth.tsx` (create)
- `services/ui/code/src/components/providers.tsx` (modify)
- `services/ui/code/src/App.tsx` (modify)
- `services/ui/code/src/components/app-shell.tsx` (modify)
- `services/ui/code/src/components/graph/org-graph.tsx` (modify)
- `services/ui/code/src/components/access/users-access-view.tsx` (modify)
**Test criteria:** `npm --prefix services/ui/code run lint` and `npm --prefix services/ui/code run build` pass with zero errors. Do not write test files in this step.
**Depends on:** Step 3C
**Status:** ⬜

### Step 4B (Impl Delegee) — Backoffice SPA (`services/backoffice`) Auth, Staff Dev Switcher, EA Tenant Creation & Signup Settings UI
**What:**
1. Add `@auth0/auth0-react` (`^2.32.0`) to `services/backoffice/code/package.json` (`package-lock.json`), and update `services/backoffice/code/src/lib/api.ts` and `services/backoffice/code/src/App.tsx`:
   - Wrap with `@auth0/auth0-react`'s `Auth0Provider` (`aud: aiorg-backoffice`) and use `useAuth0` (`loginWithRedirect`, `getAccessTokenSilently`, `logout`) when `VITE_BACKOFFICE_AUTH_MODE === 'auth0'`, and add local `dev_bypass` staff switcher + sign-out/sign-in state (`brooks@ceptionlabs.ai`, `ops@ceptionlabs.ai`) in the `App.tsx` header (`data-testid="backoffice-staff-switcher"`).
   - Add typed API client functions in `services/backoffice/code/src/lib/api.ts`:
     - `createBackofficeTenant(payload: { name: string; slug: string; initial_tokens?: number; admin_email?: string; blueprint_slug?: string; reason: string })`
     - `fetchSignupSettings()`
     - `updateSignupSettings(payload: { default_starter_tokens?: number; allow_self_signup?: boolean; reason: string })`
2. Update `services/backoffice/code/src/tabs/tenants-tab.tsx`:
   - Add **Onboarding & Starter Credit Settings** card (`data-testid="backoffice-signup-settings-card"`) showing and editing `default_starter_tokens` and `allow_self_signup` (`Early Access — Self-Signup Disabled` vs. `Self-Signup Enabled`) with a mandatory `reason` input.
   - Add **Create EA Tenant** form/dialog (`data-testid="backoffice-create-tenant-card"`) with `name`, `slug` (auto-derived from `name` until edited), `initial_tokens` (pre-filled from `default_starter_tokens`), `blueprint_slug` selector (populated from `available_blueprints`, defaulting to `b2b_saas_default`), optional `admin_email`, and mandatory `reason`.
   - Display `auth0_org_id` in the tenant detail drawer.
**Why:** Satisfies `AC3`, `AC4`, and `AC5` in `services/backoffice`.
**Files:**
- `services/backoffice/code/package.json` (modify)
- `services/backoffice/code/package-lock.json` (modify)
- `services/backoffice/code/src/lib/api.ts` (modify)
- `services/backoffice/code/src/App.tsx` (modify)
- `services/backoffice/code/src/tabs/tenants-tab.tsx` (modify)
**Test criteria:** `npm --prefix services/backoffice/code run lint` and `npm --prefix services/backoffice/code run build` pass with zero errors. Do not write test files in this step.
**Depends on:** Step 3C
**Status:** ⬜

---

## Phase 5 — End-to-End Playwright Verification & Durable Documentation Sync

### Step 5A (Test Delegee) — Playwright E2E Suite for Dev Persona/Tenant Switcher, Backoffice EA Tenant Creation, Clean Starter Org Graph, Invitations, Enterprise SSO & Sign-Out/Sign-In
**What:**
Create `services/ui/code/e2e/auth-and-onboarding.spec.ts` verifying against the live running stack (`:3000`, `:3002`, `:8888`):
1. **Zero-Click Local Auto-Login & Header User/Dev Switcher (`AC3`):**
   - Load `http://localhost:3000` with zero clicks; verify the Operational Map renders as `dev-admin` on `dogfood`.
   - Open the Header User/Dev Switcher (`data-testid="user-dev-switcher"`), switch persona to `alice@dogfood.local (Sales)`, and verify non-admin access restrictions take effect in `Users & Access`; switch back to `dev-admin (Admin)`.
   - Click **Sign Out**, verify the local Sign-In screen appears, and click **Sign in as Admin (dev-admin)** to return to the canvas.
2. **Backoffice Signup Settings & EA Tenant Creation (`AC4`, `AC5`):**
   - Open `http://localhost:3002` (`Tenants & Lifecycle` tab), update `default_starter_tokens` (e.g., to `1,250,000`) with a reason, and verify the Create EA Tenant form pre-fills `initial_tokens` from `default_starter_tokens`.
   - Create a new EA tenant (`e2e-acme-<suffix>`) with an initial `admin_email` (`founder@acme.example`) and a reason.
   - Verify the new tenant appears in the Backoffice tenants table with `1,250,000` AIOrg Tokens (`$125.00`).
3. **Clean Starter Org Graph on New Tenant (`AC4`):**
   - In `http://localhost:3000`, use the Header User/Dev Switcher to switch the active tenant to `e2e-acme-<suffix>`.
   - Verify the Operational Map renders the Clean Starter Org Graph (starter nodes & edges present, collections empty with 0 sample transcripts/CRM accounts, non-supervisor agents disabled, and `Usage & Billing` showing `1,250,000` AIOrg Tokens with 0 usage burn).
4. **Customer `Users & Access` — Invitations, Member Removal, Last-Admin Guard & Enterprise SSO (`AC6`, `AC7`):**
   - Navigate to `Users & Access` on `e2e-acme-<suffix>`.
   - Verify the initial `founder@acme.example` invitation is listed; create a new invitation for `revops@acme.example` assigned to `sales`, then revoke it.
   - Configure an `idp_group_name` (`okta-sales`) on the `Sales` RBAC group.
   - Create an Enterprise SSO connection (`Acme Okta SAML`, strategy `samlp`, domain `acme.example`), verify the connection row and self-service `ticket_url` appear, toggle status, and delete the connection.
   - Clean up the test tenant via Backoffice flag + purge (verifying `AC8` end-to-end) and restore `default_starter_tokens = 1,000,000`.
**Why:** Objectively verifies `AC3`, `AC4`, `AC5`, `AC6`, `AC7`, `AC8`, and `AC10` in a real headless browser across `services/ui`, `services/backoffice`, and `services/api`.
**Files:**
- `services/ui/code/e2e/auth-and-onboarding.spec.ts` (create)
**Test criteria:** `npx --prefix services/ui/code playwright test e2e/auth-and-onboarding.spec.ts e2e/billing.spec.ts` passes with zero regressions.
**Depends on:** Step 4A, Step 4B
**Status:** ⬜

### Step 5B (Impl Delegee) — Synchronize `./docs/` (`prd.md`, `auth.md`, `api_contract.md`, `data_architecture.md`, `data_dictionary.md`, `devops_plan.md`, `decisions.md`)
**What:**
Update durable project documentation in `./docs/` to reflect the shipped architecture and contracts:
- `docs/prd/prd.md`: EA tenant provisioning in Backoffice, configurable `default_starter_tokens`, `allow_self_signup` toggle, declarative starter blueprints (`b2b_saas_default`), customer `Users & Access` invitations/member directory, and self-service Enterprise SSO.
- `docs/architecture/auth.md`: `scripts/setup_auth0.py`, `Auth0IdentityProvider.resolve()`, automatic invitation claiming on first login, `idp_group_name` claim reconciliation, last-admin lockout protection, user removal token revocation cascade, self-service Enterprise SSO connections, `aiorg-prod-security-audit` structured logging, and the SPA `dev_bypass` Header User/Dev Switcher.
- `docs/architecture/api_contract.md`: `/v1/auth/config`, `/v1/auth/me`, `/v1/auth/dev-personas`, `/v1/onboarding/tenant`, `/v1/rbac/users`, `/v1/rbac/invitations`, `/v1/rbac/sso-connections`, `POST /v1/backoffice/tenants`, and `GET/PATCH /v1/backoffice/signup-settings`.
- `docs/architecture/data_architecture.md` & `docs/architecture/data_dictionary.md`: `013_auth0_and_tenant_onboarding.sql` (`tenants.auth0_org_id`, `platform_billing_settings.default_starter_tokens` & `allow_self_signup`, `tenant_users`, `tenant_invitations`, `tenant_sso_connections`, and new `SECURITY DEFINER` functions).
- `docs/devops_plan.md`: §10 Auth0 bootstrap & Enterprise SSO and §13.1.1 `aiorg-prod-security-audit` logger.
- `docs/decisions.md`: Record the settled decisions for Auth0 Organizations, EA tenant provisioning, declarative starter graph blueprints, and self-service Enterprise SSO.
**Why:** Keeps `./docs/` synchronized with the codebase as required by `docs/AGENTS.md`.
**Files:**
- `docs/prd/prd.md` (modify)
- `docs/architecture/auth.md` (modify)
- `docs/architecture/api_contract.md` (modify)
- `docs/architecture/data_architecture.md` (modify)
- `docs/architecture/data_dictionary.md` (modify)
- `docs/devops_plan.md` (modify)
- `docs/decisions.md` (modify)
**Test criteria:** All documentation files accurately match implemented routes, tables, env vars, and behaviors; `python3 ~/.claude/templates/validate_touch_list.py` exits `0`. Do not write test files in this step.
**Depends on:** Step 5A
**Status:** ⬜
