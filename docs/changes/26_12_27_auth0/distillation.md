# Codebase Distillation

**Branch:** `26_12_27_auth0`
**Created:** `2026-12-27`

## 1. Architecture & Docs Summary

- **Auth Architecture (`docs/architecture/auth.md`, `docs/decisions.md`, `docs/devops_plan.md` §10 & §13.1.1):**
  - **Tier 1 (Human / SPA):** Auth0 Universal Login (OAuth 2.0 Authorization Code + PKCE, `RS256` JWTs verified via JWKS) in `AUTH_MODE=auth0`; header-based `DevBypassIdentityProvider` (`X-Tenant-Slug`, `X-Actor-Id` / `X-Dev-User-Id`, `X-Dev-Groups` / `X-Dev-Group-Slug`, `X-Dev-Email`) in `AUTH_MODE=dev_bypass` (hard-blocked when `APP_ENV=prod`).
  - **Tenant Resolution:** 1:1 mapping between an AIOrg `tenants` row (`tenants.auth0_org_id`) and an Auth0 Organization (`org_id` claim on the JWT), resolved pre-RLS via a `SECURITY DEFINER` function `resolve_tenant_by_auth0_org_id(org_id)` and rejecting suspended/flagged tenants (`tenants.status != 'active'`) with `403`.
  - **RBAC & IdP Group Claim Sync:** AIOrg's 4-level resource RBAC (`rbac_groups`, `rbac_group_members`, `rbac_swimlane_permissions`, `rbac_node_permissions`) remains in Postgres. When a user logs in via Auth0, `Auth0IdentityProvider` reconciles `rbac_groups.idp_group_name` against the JWT's IdP `groups` claim and automatically claims any pending `tenant_invitations` matching the user's verified `email` into `rbac_group_members`.
  - **Tier 2 (Programmatic / MCP):** Personal API Keys (`aiorg_pat_...`) and MCP OAuth 2.1 tokens (`aiorg_mcp_...`) in `services/api/code/aiorg/access_tokens.py` remain unchanged; `get_auth_context()` checks `aiorg_pat_` / `aiorg_mcp_` prefixes via `_resolve_aiorg_bearer()` before delegating to `identity_provider.resolve(...)`.
  - **Backoffice Staff Auth (`services/api/code/aiorg/backoffice_auth.py`):** Already verifies `RS256` JWTs via `PyJWKClient` when `BACKOFFICE_AUTH_MODE=auth0` (`aud: aiorg-backoffice`, email claim matched against `backoffice_staff` via `backoffice_verify_staff(email)`) and supports `X-Backoffice-Staff` / `Bearer bo_dev_<email>` in `dev_bypass`.
  - **Security Audit Logging (`docs/devops_plan.md` §13.1.1):** Structured JSON log stream (`aiorg-prod-security-audit`, `logging.getLogger("aiorg.security_audit")`) required for JWT failures, invitation create/accept/revoke, user removal, RBAC group changes, Enterprise SSO connection changes, secret CRUD, PAT/OAuth grant changes, and Backoffice mutations.

## 2. Settled Approach & Key Touchpoints

1. **Database Migration (`services/db/migrations/013_auth0_and_tenant_onboarding.sql`, `services/db/Dockerfile.dev`):**
   - `tenants.auth0_org_id text unique`
   - `platform_billing_settings.default_starter_tokens numeric(18, 2) not null default 1000000.00` and `allow_self_signup boolean not null default false`
   - RLS-isolated tables (`ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` on `current_tenant_id()`): `tenant_users`, `tenant_invitations`, `tenant_sso_connections`
   - `SECURITY DEFINER` helpers: `resolve_tenant_by_auth0_org_id`, `set_tenant_auth0_org_id`, `get_public_signup_settings`, `backoffice_get_signup_settings`, `backoffice_update_signup_settings`, `backoffice_create_tenant`, `create_self_serve_tenant`, `grant_tenant_starter_tokens`, plus updated `backoffice_list_tenants`, `backoffice_get_tenant_detail`, and `backoffice_mark_tenant_purged`.
2. **One-Time Auth0 Bootstrap (`scripts/setup_auth0.py`), Management Client (`services/api/code/aiorg/auth0_mgmt.py`) & Security Audit Logger (`services/api/code/aiorg/security_audit.py`):**
   - `scripts/setup_auth0.py` (modeled on `scripts/setup_stripe_sandbox.py`, stdlib `urllib.request`) idempotently provisions Customer API (`https://api.aiorg.ceptionlabs.ai`), Backoffice API (`aiorg-backoffice`), Customer SPA, Backoffice SPA, Post-Login Action `aiorg-enrich-token-claims`, EA signup policy (`disable_signup = true`), and starter `dogfood` Auth0 Organization.
   - `aiorg/auth0_mgmt.py` wraps Auth0 Management API v2 (`httpx` + cached M2M token) with deterministic local fallback (`org_local_<slug>`, `inv_local_<id>`, `con_local_<id>`) when Management API credentials are unset.
3. **Declarative Starter Graph Blueprints (`services/api/code/aiorg/blueprints/b2b_saas_default.json` & `services/api/code/aiorg/blueprints/__init__.py`):**
   - Extracts the Clean Starter Org Graph into a versioned JSON blueprint (`b2b_saas_default.json`) materialized by `materialize_starter_graph(conn, *, tenant_id, tenant_slug, blueprint_slug="b2b_saas_default", initial_admin_user_id=None)` (re-exported as `seed_tenant_starter_graph` in `seed.py`).
   - Materializes starter contexts, guidance/document markdown, empty collections (including empty CRM collections), starter agents & edges (all non-supervisor agents `is_enabled = False`, `Agent Supervisor` `is_enabled = True`), tenant-scoped surface keys (`pk_{tenant_slug}_inbound_sdr`, `pk_{tenant_slug}_in_app_support`), and default RBAC groups, then wipes bootstrap `usage_events`/`billing_ledger_entries` before applying the starter token credit.
4. **Customer & Backoffice SPAs (`services/ui`, `services/backoffice`):**
   - `services/ui/code/src/lib/auth.tsx` installs a single idempotent `window.fetch` wrapper for `apiBase` (omitting `X-Dev-*` headers on the unmodified default `dogfood`/`dev-admin` state in `dev_bypass` so Playwright `page.route` overrides in `billing.spec.ts` and `mcp-and-chat.spec.ts` never collide, and attaching `X-Tenant-Slug`, `X-Dev-User-Id`, `X-Dev-Group-Slug`, `X-Dev-Email` when a persona/tenant is selected in the Header User/Dev Switcher, or `Authorization: Bearer <jwt>` in `auth0` mode).
   - Both SPAs use `@auth0/auth0-react` (`^2.32.0`) for standard Auth0 Universal Login, silent token renewal (`getAccessTokenSilently`), and `?invitation`/`?organization` parameter forwarding in `auth0` mode while keeping zero-click local login in `dev_bypass` mode.
