# PRD — Auth0 Authentication, EA Tenant Enablement & Prod Readiness (`26_12_27_auth0`)

## 1. Problem Statement

AIOrg's control plane (`services/api`), customer SPA (`services/ui`), and Ception Labs backoffice (`services/backoffice`) currently run on `AUTH_MODE=dev_bypass` locally, while `Auth0IdentityProvider.resolve()` in `services/api/code/aiorg/auth.py:218` is still a `501` stub and `tenants.auth0_org_id` is documented in `docs/architecture/auth.md:11` but not yet added in SQL migrations (`services/db/migrations/001_initial_schema.sql:10`–`012_backoffice_functions.sql`). Before deploying to production (`app.aiorg.ceptionlabs.ai`, `backoffice.aiorg.ceptionlabs.ai`, `api.aiorg.ceptionlabs.ai`), AIOrg needs:
1. One-time automated Auth0 tenant setup (`scripts/setup_auth0.py`) driven by root Auth0 Management credentials stored in Dashlane (`dl://...`), provisioning the required APIs, SPA applications, Post-Login Action, and starter `dogfood` Organization, while calling out any credentials to add to Dashlane.
2. End-to-end Auth0 RS256 JWT verification (`AUTH_MODE=auth0`), Organization (`org_id`) tenant resolution, IdP group sync, and SPA Universal Login across `services/ui` and `services/backoffice`, while preserving zero-click local login (`AUTH_MODE=dev_bypass`) with a header persona/tenant switcher.
3. Early Access (EA) customer tenant enablement in `services/backoffice` with public self-signup disabled initially (`allow_self_signup = false`), a platform-configurable `default_starter_tokens` credit applied through the standard credit ledger mechanism, and a platform toggle in Backoffice to enable self-signup post-EA without code changes.
4. Full customer `Users & Access` (`services/ui/code/src/components/access/users-access-view.tsx`) lifecycle: Tenant Admin user invitations, member directory/removal, and self-service Enterprise SSO (SAML/OIDC Organization Connections) with `rbac_groups.idp_group_name` claim mapping.

---

## 2. Deployment URLs & Auth0 Application Topology

Auth0 configuration (`scripts/setup_auth0.py`) registers both production (`ceptionlabs.ai`, per `docs/devops_plan.md:94`) and local development origins:

| Surface | Production URL | Local URL | Auth0 Entity & Configuration |
|---|---|---|---|
| **Customer SPA (`services/ui`)** | `https://app.aiorg.ceptionlabs.ai` | `http://localhost:3000`, `http://127.0.0.1:3000` | **Auth0 SPA Application (`AIOrg Customer App`)** — Organizations enabled (`require` when `allow_self_signup = false`, `both` when `allow_self_signup = true`); Allowed Callback URLs, Allowed Logout URLs, Allowed Web Origins, and CORS for both prod and local URLs |
| **Backoffice SPA (`services/backoffice`)** | `https://backoffice.aiorg.ceptionlabs.ai` | `http://localhost:3002`, `http://127.0.0.1:3002` | **Auth0 SPA Application (`AIOrg Ception Labs Backoffice`)** — Standard non-org login for Ception Labs staff; requests audience `aiorg-backoffice`; Allowed Callback/Logout/Web Origins for `:3002` and `backoffice.aiorg.ceptionlabs.ai` |
| **Control Plane API (`services/api`)** | `https://api.aiorg.ceptionlabs.ai` | `http://localhost:8888` | **Two Auth0 API Resource Servers (Audiences):**<br>1. Customer API: `https://api.aiorg.ceptionlabs.ai` (`RS256`, `AUTH0_AUDIENCE`)<br>2. Backoffice API: `aiorg-backoffice` (`RS256`, `BACKOFFICE_AUTH0_AUDIENCE`) |
| **Marketing Website (`services/website`)** | `https://aiorg.ceptionlabs.ai` | `http://localhost:3001` | Public marketing site; links/redirects authenticated entrypoints to `https://app.aiorg.ceptionlabs.ai` |

Production CORS in `services/api/code/app.py:40` must also include `https://app.aiorg.ceptionlabs.ai` and `https://aiorg.ceptionlabs.ai` alongside `https://backoffice.aiorg.ceptionlabs.ai` and `localhost` ports (`docs/devops_plan.md:111`).

---

## 3. Dashlane (`dl://`) & `.env` Secret Contract

All sensitive credentials live in Dashlane and are referenced via `dl://...` in `devops/local/.env` and `devops/prod/.env` (resolved in memory via `devops/resolve_secrets.sh:1`; never committed as raw secrets):

1. **Root Auth0 Management Credentials in Dashlane (Used by `scripts/setup_auth0.py` and `services/api` Management Client):**
   - `AUTH0_DOMAIN` (Auth0 tenant domain, e.g. `<tenant>.us.auth0.com`, or `dl://...` reference)
   - `AUTH0_MGMT_CLIENT_ID` (`dl://...` reference to the Auth0 Management M2M Client ID)
   - `AUTH0_MGMT_CLIENT_SECRET` (`dl://...` reference to the Auth0 Management M2M Client Secret)
2. **Provisioned Auth0 Identifiers & Dashlane Callouts:**
   - `scripts/setup_auth0.py` idempotently provisions the Customer & Backoffice APIs (`AUTH0_AUDIENCE=https://api.aiorg.ceptionlabs.ai`, `BACKOFFICE_AUTH0_AUDIENCE=aiorg-backoffice`), the Customer & Backoffice SPA Applications (`VITE_AUTH0_CLIENT_ID`, `VITE_BACKOFFICE_AUTH0_CLIENT_ID`), the Post-Login Action (injecting `email`, `name`, and IdP `groups` claims into access tokens), the EA database connection policy (`disable_signup = true`), and the starter `dogfood` Auth0 Organization (`DEFAULT_TENANT_AUTH0_ORG_ID`).
   - Public OAuth identifiers (`AUTH0_DOMAIN`, `AUTH0_AUDIENCE`, `BACKOFFICE_AUTH0_AUDIENCE`, `VITE_AUTH0_CLIENT_ID`, `VITE_BACKOFFICE_AUTH0_CLIENT_ID`, `DEFAULT_TENANT_AUTH0_ORG_ID`) contain no secret material, while `AUTH0_MGMT_CLIENT_ID` and `AUTH0_MGMT_CLIENT_SECRET` stay strictly `dl://...` references in `devops/local/.env` and `devops/prod/.env`.
   - Whenever any new secret is generated or required in Dashlane, we will explicitly call out the item name/field to add to Dashlane and the `dl://...` reference to set in `.env`.

---

## 4. Goals

1. **Idempotent One-Time Auth0 Setup (`scripts/setup_auth0.py`):**
   - Modeled on `scripts/setup_stripe_sandbox.py:1`, run via `eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_auth0.py`.
   - Uses `AUTH0_DOMAIN`, `AUTH0_MGMT_CLIENT_ID`, and `AUTH0_MGMT_CLIENT_SECRET` to idempotently create/update:
     - Customer API (`https://api.aiorg.ceptionlabs.ai`, `RS256`) and Backoffice API (`aiorg-backoffice`, `RS256`).
     - Customer SPA (`app.aiorg.ceptionlabs.ai` + `localhost:3000`) and Backoffice SPA (`backoffice.aiorg.ceptionlabs.ai` + `localhost:3002`) with callback, logout, and web origins.
     - Deployed Post-Login Action bound to the `post-login` trigger that stamps `email`, `name`, and IdP `groups` claims onto issued access tokens.
     - Database connection (`Username-Password-Authentication`) enabled for the Customer & Backoffice apps and Organizations, with `disable_signup = true` for EA.
     - Starter `dogfood` Auth0 Organization synced to the local `dogfood` tenant (`tenants.auth0_org_id`) and initial admin membership/invitation if requested.
   - Emits a single JSON summary to stdout and never prints secrets or tokens.
2. **Runtime Auth0 Verification (`AUTH_MODE=auth0`), Directory Sync & Security Audit Logging:**
   - Complete `Auth0IdentityProvider.resolve()` in `services/api/code/aiorg/auth.py:218` using `PyJWT[crypto]` (`PyJWKClient` against `https://{AUTH0_DOMAIN}/.well-known/jwks.json`, matching `services/api/code/aiorg/backoffice_auth.py:56`):
     - Verify RS256 signature, `iss`, `aud` (`AUTH0_AUDIENCE`), and `exp`.
     - Resolve tenant via `SECURITY DEFINER` lookup on `tenants.auth0_org_id = claims['org_id']` and verify `tenants.status == 'active'`.
     - Map `sub` → `actor_id`, upsert `tenant_users` directory metadata (`user_id`, `email`, `display_name`, `last_seen_at`), claim any pending `tenant_invitations` matching the user's verified email by inserting their pre-assigned `rbac_group_members` rows, sync any IdP group claims matching `rbac_groups.idp_group_name` into `rbac_group_members`, and return `AuthContext` (including `email`).
   - Emit structured PII-safe security audit events to `logging.getLogger("aiorg.security_audit")` (`aiorg-prod-security-audit`, `docs/devops_plan.md:751`) on auth failures, RBAC group/permission mutations, secret CRUD, user invitations/removals, and SSO config changes.
3. **Simple Local Login (`AUTH_MODE=dev_bypass`) + Real Auth0 SPA Mode (`AUTH_MODE=auth0`):**
   - **Local `AUTH_MODE=dev_bypass` (default in `devops/local/.env:7`):** Zero-click auto-login as `dev-admin` (`dogfood`) in `services/ui` and `brooks@ceptionlabs.ai` in `services/backoffice`, plus a compact **User / Dev Switcher** menu in the `AppShell` header (`services/ui/code/src/components/app-shell.tsx:100`) and Backoffice header (`services/backoffice/code/src/App.tsx:72`) to switch local personas/groups (`dev-admin`, `sales`, `viewer`, etc.), switch tenants, or sign out to preview the login gate and sign back in with one click.
   - **`AUTH_MODE=auth0` (prod and local Auth0 testing):** Full Auth0 Universal Login (Authorization Code + PKCE) in both `services/ui` and `services/backoffice`, centralized auth header injection on all API fetches Targeting `apiBase`, and header user identity + Sign Out.
4. **Early Access (EA) Account Enablement, Configurable Starter Credit & Post-EA Self-Signup Toggle:**
   - **Configurable Default Starter Credit in Backoffice:** Extend `platform_billing_settings` (`services/db/migrations/011_usage_and_billing.sql:46`) with `default_starter_tokens numeric(18, 2) not null default 1000000.00` (`$100.00` equivalent) and `allow_self_signup boolean not null default false`, both editable in `services/backoffice` (`Rates & Margins` / platform settings) with mandatory `reason` audit logging.
   - **Backoffice EA Tenant Provisioning (`services/backoffice` → `Tenants & Lifecycle`):** Staff can create a new customer tenant (`name`, `slug`, `initial_tokens` pre-filled from `default_starter_tokens`, initial admin `email`, `reason`). The backend:
     1. Creates the `tenants` row (`status = 'active'`, `token_balance = 0`).
     2. Seeds a **Clean Starter Org Graph** (`seed_tenant_starter_graph` in `services/api/code/aiorg/seed.py`: standard starter nodes, wiring, guidance documents, `Agent Supervisor` singleton, and default RBAC groups `admins`, `security-it`, plus the 6 department groups, with **empty collections** and all non-supervisor agents starting `is_enabled = false`), clearing any bootstrap `usage_events` / `billing_ledger_entries` produced during seed commits.
     3. Credits `initial_tokens` (when `> 0`) through the normal credit/ledger mechanism (`backoffice_adjust_tenant_tokens` / `billing_ledger_entries` with `entry_type = 'seed_grant'` and `backoffice_audit_log` entry).
     4. Creates the Auth0 Organization (`tenants.auth0_org_id`) and sends an Auth0 Organization invitation to the initial admin email pre-assigned to the `admins` group.
   - **Post-EA Self-Signup Toggle (`allow_self_signup`):** When `allow_self_signup = false` (EA default), uninvited users cannot self-register or create tenants (`403`). When toggled `true` in Backoffice post-EA, the backend updates the Auth0 connection signup setting and enables `POST /v1/onboarding/tenant` so a newly signed-up user without an `org_id` can create their own tenant + Auth0 Organization (seeded with the Clean Starter Org Graph, `admins` membership, and `default_starter_tokens` credited via the normal ledger mechanism).
   - **Restrict `/v1/seed/dogfood`:** Update `services/ui/code/src/components/graph/org-graph.tsx:172` and `POST /v1/seed/dogfood` so automatic dogfood sample seeding runs only for the `dogfood` tenant.
5. **Customer `Users & Access` — User Invitations, Member Directory & Self-Service Enterprise SSO:**
   - **User Invitations & Member Management (`services/ui/code/src/components/access/users-access-view.tsx`):** Tenant Admins (`is_admin = true`) can view active tenant members (with email, name, `user_id`, assigned `rbac_groups`, and last activity) and pending invitations, invite users by email with selected `rbac_groups` (calling Auth0 Organization invitations API + storing `tenant_invitations`), resend/revoke pending invitations, and remove members from the tenant (revoking Auth0 Organization membership, deleting `rbac_group_members`, and revoking the user's active MCP OAuth grants and Personal API Keys).
   - **Self-Service Enterprise SSO (SAML / OIDC) & IdP Group Claim Mapping:** Tenant Admins can view, create/link, enable, and remove Auth0 Organization Enterprise SSO connections (Okta, Google Workspace, Microsoft Entra ID, or generic SAML/OIDC, including self-service SSO ticket generation / connection parameters) in `Users & Access`, and edit `idp_group_name` on any `rbac_groups` row in the UI so SSO group claims automatically sync into `rbac_group_members`.
   - **§9.5 Tenant Purge Integration:** Extend `backoffice.purge_tenant` (`services/api/code/aiorg/backoffice.py:643`) to best-effort delete the tenant's Auth0 Organization (`tenants.auth0_org_id`) via the Auth0 Management API per `docs/devops_plan.md:590`.

---

## 5. Non-Goals

- Replacing AIOrg Postgres 4-level resource RBAC (`rbac_groups`, `rbac_swimlane_permissions`, `rbac_node_permissions`) with Auth0 global Roles.
- Replacing Tier 2 MCP OAuth 2.1 (`aiorg_mcp_...`) or Personal API Keys (`aiorg_pat_...`), which continue to work unchanged alongside Auth0 user sessions.
- Individual user/contact DSAR export and unstructured transcript redaction (`docs/devops_plan.md:597` §9.6, deferred to its own change).
- Executing the production AWS CDK deployment itself on this branch (this change completes and verifies the Auth0 application, DB, and setup prerequisites so `main` is ready to deploy).

---

## 6. Constraints

- **Secrets in Dashlane only:** Never write raw credentials to `devops/local/.env`, `devops/prod/.env`, or git; store all confidential Auth0 credentials in Dashlane (`dl://...`) and resolve them in memory via `devops/resolve_secrets.sh:1`.
- **Implementation vs. Test separation:** Implementation delegees never write or edit test files; separate spec-driven test delegees write unit, integration, and Playwright E2E tests directly from the spec.
- **Zero-friction local dev & CI:** Default `AUTH_MODE=dev_bypass` must keep `./dev_start.sh`, `pytest`, and Playwright E2E tests running with zero external Auth0 network dependencies when Auth0 Management API is not configured, while supporting live Auth0 Management/JWKS verification when configured.
- **UI design token compliance:** All new UI in `services/ui` and `services/backoffice` must strictly use semantic tokens from `src/index.css` (`docs/architecture/ui_framework.md`) and pass `npm run lint` (`oxlint && node scripts/check-tokens.mjs`).

---

## 7. Acceptance Checks

1. **Migration `013_auth0_and_tenant_onboarding.sql`:** Applies cleanly on fresh (`services/db/Dockerfile.dev`) and existing Postgres volumes, adding `tenants.auth0_org_id` (unique partial index where non-null), `platform_billing_settings.default_starter_tokens` (`1000000.00`) and `allow_self_signup` (`false`), `tenant_users`, `tenant_invitations`, `tenant_sso_connections` under RLS, and `SECURITY DEFINER` helpers for Auth0 `org_id` tenant lookup, invitation/user resolution, and Backoffice tenant provisioning/signup settings.
2. **One-Time Auth0 Provisioning (`scripts/setup_auth0.py`):** Running `eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_auth0.py` against the Dashlane root Auth0 Management credentials idempotently provisions/updates the Customer API (`https://api.aiorg.ceptionlabs.ai`), Backoffice API (`aiorg-backoffice`), Customer SPA (`app.aiorg.ceptionlabs.ai` + `localhost:3000`), Backoffice SPA (`backoffice.aiorg.ceptionlabs.ai` + `localhost:3002`), Post-Login Action (`email`, `name`, `groups`), EA signup disablement, and starter `dogfood` Organization, printing a structured JSON summary without leaking secrets.
3. **Customer & Backoffice Runtime JWT Verification (`AUTH_MODE=auth0`):** `Auth0IdentityProvider.resolve()` in `services/api/code/aiorg/auth.py` verifies RS256 tokens via JWKS, resolves active tenants by `tenants.auth0_org_id` (`org_id`), rejects missing/invalid/expired tokens (`401`), wrong audiences, or non-active/unknown orgs (`403`), auto-claims pending `tenant_invitations` by verified email into `rbac_group_members`, syncs `rbac_groups.idp_group_name` claims, and emits structured `aiorg.security_audit` events on failures and privileged actions.
4. **EA Tenant Provisioning, Starter Credit & Post-EA Self-Signup Toggle:** Backoffice (`POST /v1/backoffice/tenants`, `services/backoffice`) creates a new tenant with a Clean Starter Org Graph (empty collections, non-supervisor agents off, zero bootstrap usage debit), credits the configurable starter token amount (`default_starter_tokens` or per-tenant override) through the standard ledger/adjustment mechanism, creates the Auth0 Organization, and invites the initial admin into `admins`. Toggling `allow_self_signup` in Backoffice (`PATCH /v1/backoffice/signup-settings` with mandatory `reason`) gates `POST /v1/onboarding/tenant` (`403` when `false`, provisions tenant + Clean Starter Org Graph + `default_starter_tokens` credit when `true`).
5. **Customer `Users & Access` Invitations, Members & Enterprise SSO:** Tenant Admins can list/invite/revoke/remove tenant users (`GET/POST/DELETE /v1/rbac/users`, `/v1/rbac/invitations`), configure/enable/remove Organization Enterprise SSO connections and self-service tickets (`GET/POST/PATCH/DELETE /v1/rbac/sso-connections`), and edit `rbac_groups.idp_group_name` in `services/ui`. Removing a user revokes their Auth0 Org membership, `rbac_group_members`, and active MCP/PAT tokens.
6. **Local `AUTH_MODE=dev_bypass` & `AUTH_MODE=auth0` UI Parity:** In `AUTH_MODE=dev_bypass`, `services/ui` (`:3000`) and `services/backoffice` (`:3002`) auto-login with zero clicks and provide a header User / Dev Switcher (switching personas/groups, tenants, or signing out/in); in `AUTH_MODE=auth0`, both SPAs enforce Auth0 Universal Login, attach `Authorization: Bearer <jwt>` to all API requests (including chat streaming and MCP OAuth consent), and pass `npm run lint`, `npm run build`, `pytest`, and Playwright E2E verification.

---

## 8. Edge Cases

1. **Invited User First Login (`email` → `sub` binding):** When a Tenant Admin (or Backoffice EA provisioning) invites `alice@acme.com` with pre-selected `rbac_groups` (`admins` or `sales`), `alice@acme.com` does not have an Auth0 `sub` in `rbac_group_members` yet. On Alice's first authenticated API call (`get_auth_context`), the backend matches her verified JWT `email` against pending `tenant_invitations` for that `tenant_id`, inserts her `sub` into `rbac_group_members` for each invited group, upserts `tenant_users`, and marks the invitation `accepted`.
2. **IdP Group Claim Drift on Enterprise SSO Login:** When a user logs in via an Enterprise SSO connection carrying a `groups` claim, `Auth0IdentityProvider` syncs only `rbac_groups` rows that have a non-null `idp_group_name` (adding the user to matching mapped groups and removing them from mapped groups no longer present in the IdP claim) without clobbering manually assigned groups where `idp_group_name IS NULL`.
3. **User Removal Token & Session Invalidation:** When a Tenant Admin removes a user from the tenant (`DELETE /v1/rbac/users/{user_id}`), the backend must atomically remove the user from Auth0 Organization membership, delete their `rbac_group_members` and `tenant_users` rows, and set `revoked_at = now()` on all of that user's `mcp_oauth_grants` and `api_keys` in that tenant so background scripts or MCP clients lose access immediately.
4. **Preventing Last-Admin Lockout:** `DELETE /v1/rbac/users/{user_id}` and `PATCH /v1/rbac/groups/{group_id}` must reject removing the last remaining member of a tenant-admin group (`is_tenant_admin = true`) with `400 Bad Request` so a tenant cannot accidentally lock out all admins.
5. **Bootstrap Seeding vs. Token Metering (`seed_tenant_starter_graph`):** `commit.commit_document` (`services/api/code/aiorg/commit.py`) records `document_commit` usage events and debits `tenants.token_balance`. Just as `seed_dogfood()` (`services/api/code/aiorg/seed.py:300`) clears bootstrap usage rows after seeding, `seed_tenant_starter_graph()` must wipe bootstrap `usage_events` and `billing_ledger_entries` for the new tenant before applying the configurable starter credit (`default_starter_tokens`) via the standard credit ledger mechanism.
6. **Non-Dogfood Canvas Load (`org-graph.tsx:172`):** `services/ui/code/src/components/graph/org-graph.tsx:172` currently fires `POST /v1/seed/dogfood` on initial mount. If an authenticated user belongs to another tenant (`acme`), calling `/v1/seed/dogfood` is unnecessary and wrong; `org-graph.tsx` and `/v1/seed/dogfood` must only seed dogfood when the current tenant is `dogfood` (or when `GET /v1/graph` is empty on `dogfood`).
7. **Graceful Local Mode Without Live Auth0 Management Creds:** When running unit/E2E tests or local `AUTH_MODE=dev_bypass` without live Auth0 Management API calls, tenant creation, user invitations, and SSO connection CRUD must work deterministically against Postgres (recording a local/mock `auth0_org_id` / invitation / connection state when Auth0 Management client is in local stub mode, and calling the real Auth0 Management API when configured).

---

## 9. Blast Radius

- **Database Schema (`services/db/migrations/013_auth0_and_tenant_onboarding.sql`, `services/db/Dockerfile.dev`):**
  - `tenants`: add `auth0_org_id text` (unique partial index).
  - `platform_billing_settings`: add `default_starter_tokens numeric(18, 2) not null default 1000000.00` and `allow_self_signup boolean not null default false`.
  - New tenant-scoped tables under RLS (`app_user`): `tenant_users`, `tenant_invitations`, `tenant_sso_connections`.
  - New/updated `SECURITY DEFINER` functions for `resolve_tenant_by_auth0_org_id`, `claim_user_identity_and_invitations`, `backoffice_create_tenant`, `backoffice_get_signup_settings`, `backoffice_update_signup_settings`, and updated `backoffice_list_tenants` / `backoffice_get_tenant_detail` (exposing `auth0_org_id`).
- **Backend Auth & Domain (`services/api/`):**
  - `services/api/requirements.txt`: add `PyJWT[crypto]==2.10.1`.
  - `services/api/code/aiorg/auth.py`: implement `Auth0IdentityProvider`, `AuthContext.email`, IdP group sync, invitation claiming, and security audit logging.
  - `services/api/code/aiorg/auth0_mgmt.py` (new): Auth0 Management API client (M2M token caching, Organization create/delete, invitations, members, Enterprise SSO connections & self-service tickets) with clean local fallback when running offline tests.
  - `services/api/code/aiorg/security_audit.py` (new): structured `aiorg-prod-security-audit` emitter (`docs/devops_plan.md` §13.1.1) wired into `auth.py`, `nodes.py`, `secrets.py`, and `backoffice.py`.
  - `services/api/code/aiorg/blueprints/b2b_saas_default.json` & `services/api/code/aiorg/blueprints/__init__.py` (new) + `services/api/code/aiorg/seed.py`: extract declarative starter graph blueprint (`b2b_saas_default.json`) and `materialize_starter_graph(conn, tenant_id=..., tenant_slug=..., blueprint_slug="b2b_saas_default")` (re-exported as `seed_tenant_starter_graph`) so new tenants get the Clean Starter Org Graph while `seed_dogfood()` preserves full sample data.
  - `services/api/code/aiorg/nodes.py` & `handlers/nodes.py`: add tenant user directory, invitation, and SSO connection endpoints + last-admin lockout protection.
  - `services/api/code/aiorg/backoffice.py` & `handlers/backoffice.py`: add EA tenant provisioning (`POST /v1/backoffice/tenants`), `default_starter_tokens` + `allow_self_signup` settings (`GET/PATCH /v1/backoffice/signup-settings`), and Auth0 Organization deletion in `purge_tenant`.
  - `services/api/code/app.py`: add `https://app.aiorg.ceptionlabs.ai` and `https://aiorg.ceptionlabs.ai` to `CORSMiddleware` `allow_origins`.
- **Customer UI (`services/ui/code/src/`):**
  - Auth context/provider + global `apiBase` fetch interceptor so all 60+ `fetch(`${apiBase}/...`)` call sites automatically attach either the Auth0 `Bearer` JWT (`AUTH_MODE=auth0`) or the active local persona/tenant headers (`AUTH_MODE=dev_bypass`).
  - `AppShell` header User / Dev Switcher + Sign Out (`services/ui/code/src/components/app-shell.tsx`).
  - Self-signup tenant onboarding screen when `allow_self_signup = true` and a logged-in user has no tenant yet.
  - `Users & Access` (`services/ui/code/src/components/access/users-access-view.tsx`): add Team Members & Invitations section, Enterprise SSO Connections section, and `idp_group_name` input on RBAC groups.
- **Backoffice UI (`services/backoffice/code/src/`):**
  - Auth0 SPA login / `Bearer` token support alongside local `X-Backoffice-Staff` switcher (`services/backoffice/code/src/App.tsx`, `src/lib/api.ts`).
  - `Tenants & Lifecycle` tab (`services/backoffice/code/src/tabs/tenants-tab.tsx`): "Create EA Tenant" modal/form (`name`, `slug`, `initial_tokens` pre-filled from `default_starter_tokens`, `admin_email`, `reason`) and `allow_self_signup` + `default_starter_tokens` platform controls.
- **Scripts & Environment (`scripts/setup_auth0.py`, `devops/local/.env`, `devops/prod/.env`, `services/docker-compose.dev.yml`):**
  - `scripts/setup_auth0.py` one-time setup script.
  - `AUTH0_*` and `VITE_AUTH0_*` variable wiring in `.env` and `docker-compose.dev.yml`.

---

## 10. Open Questions

None — all product and scope questions were resolved in Pass 1 and Pass 2:
- **EA Account Enablement & Post-EA Self-Signup:** Provision EA tenants from `services/backoffice` (`Tenants & Lifecycle` tab) and provide a platform-level `allow_self_signup` toggle in Backoffice for post-EA self-signup.
- **Customer `Users & Access` Scope:** Include both Tenant Admin user invitations/member management AND self-service Enterprise SSO (SAML/OIDC) connection setup + `idp_group_name` mapping in this change.
- **Local Login Experience:** Keep zero-click auto-login as `dev-admin` in `AUTH_MODE=dev_bypass` with a header User / Dev Switcher to switch personas/tenants or sign out.
- **New Tenant Starter Canvas:** Seed a **Clean Starter Org Graph** (standard starter nodes, wiring, guidance docs, `Agent Supervisor`, and default RBAC groups, with empty collections and non-supervisor agents starting `off`), and restrict `/v1/seed/dogfood` to `dogfood`.
- **New Tenant Starter Token Grant:** Make `default_starter_tokens` configurable in Backoffice (`platform_billing_settings`, pre-filling the EA tenant creation form and used on self-signup) and credit it through the normal credit/ledger mechanism after starter graph seeding.

---

## 11. Risks & Mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| **Missing `email` or `groups` claims on Auth0 custom API access tokens** (Auth0 omits profile claims on custom-audience access tokens by default) | High | High | `scripts/setup_auth0.py` deploys and binds an idempotent Auth0 Post-Login Action that explicitly copies `event.user.email`, `event.user.name`, and IdP `groups` onto the access token claims; backend also accepts both standard (`email`) and namespaced (`https://aiorg.ceptionlabs.ai/email`) claim keys. |
| **60+ direct `fetch()` calls in `services/ui` missing Auth0 `Bearer` or local persona headers** | Medium | High | Install a single auth-aware `window.fetch` wrapper in `services/ui` (`src/lib/auth.tsx`) scoped to requests starting with `apiBase`, so every existing component, TanStack Query hook, streaming chat request, and OAuth consent call receives auth headers automatically. |
| **Starter graph seeding debiting a new tenant's token balance** | Medium | High | `seed_tenant_starter_graph` wipes bootstrap `usage_events` and `billing_ledger_entries` for the new tenant inside the seed transaction before crediting `initial_tokens` via the standard credit ledger function. |
| **Accidental removal of the last Tenant Admin** | Low | Medium | Enforce a server-side check in `nodes.py` preventing deletion/demotion of the last member in `is_tenant_admin = true` groups. |
