# Testing Plan

**Branch:** `26_12_27_auth0`
**Created:** `2026-12-27`

> **Hard Delegation Rule:** Implementation delegees (`Impl Delegee`) **never** write or edit test files (`tests/*`, `e2e/*`, `*.spec.ts`, `test_*.py`). Dedicated spec-driven test delegees (`Test Delegee`) author unit, integration, and Playwright E2E tests directly from `prd.md`, `approach.md`, and `change_contract.json`.

---

## New Tests to Write

| Test Suite / File | Step | What it Verifies |
|-------------------|------|------------------|
| `services/api/code/tests/test_auth0_setup_and_mgmt.py` | Step 1C (`Test Delegee`) | 1. Postgres RLS isolation on `tenant_users`, `tenant_invitations`, and `tenant_sso_connections` (tenant A cannot read/write tenant B rows).<br>2. `SECURITY DEFINER` helpers (`resolve_tenant_by_auth0_org_id`, `get_public_signup_settings`, `backoffice_get_signup_settings`, `backoffice_update_signup_settings`, `backoffice_create_tenant`, `create_self_serve_tenant` when `allow_self_signup` is `false` vs. `true`, `grant_tenant_starter_tokens`, and `backoffice_mark_tenant_purged`).<br>3. `scripts/setup_auth0.py` idempotent create-when-missing and update-when-existing behavior against a mocked Auth0 Management API server (including `initiate_login_uri` on SPA clients and namespaced custom claims in `aiorg-enrich-token-claims`), verifying zero secrets printed to stdout.<br>4. `aiorg/auth0_mgmt.py` M2M token caching, HTTP request payloads (`ensure_organization` with `enabled_connections`, `add_organization_members`, `sync_self_signup_policy`, invitations, and SSO connections), and deterministic local fallback when Management API credentials are unset.<br>5. `aiorg/security_audit.py` structured JSON emission (`log_group = "aiorg-prod-security-audit"`) and secret redaction. |
| `services/api/code/tests/test_auth0_jwt_and_audit.py` | Step 2B (`Test Delegee`) | 1. `Auth0IdentityProvider.resolve()` `RS256` signature verification via JWKS (`iss`, `aud`, `exp`, `sub`, `email`, `org_id`).<br>2. Rejection (`401`) of expired, wrong-audience, wrong-issuer, or tampered JWTs with `aiorg-prod-security-audit` denied log emission.<br>3. Rejection (`403`) of missing/unknown `org_id` on tenant-scoped `/v1/*` routes or suspended/flagged tenants (`tenants.status != 'active'`).<br>4. Disjoint audience enforcement: backoffice token (`aud: aiorg-backoffice`) rejected on customer routes; customer token (`aud: https://api.aiorg.ceptionlabs.ai`) rejected on `/v1/backoffice/*`.<br>5. Automatic claiming of pending `tenant_invitations` by verified `email` into `rbac_group_members` (`status = 'accepted'`) on first login.<br>6. Reconciliation of `rbac_groups` where `nullif(trim(idp_group_name), '') is not null` from the JWT `groups` claim without modifying manually managed groups (`idp_group_name` is `NULL` or `""`).<br>7. Continued PAT (`aiorg_pat_*`) and MCP OAuth (`aiorg_mcp_*`) bearer authentication under `AUTH_MODE=auth0`.<br>8. `GET /v1/auth/config`, `GET /v1/auth/me`, and `GET /v1/auth/dev-personas` (`404` when `AUTH_MODE=auth0`). |
| `services/api/code/tests/test_onboarding_and_rbac_directory.py` & `services/api/code/tests/test_backoffice.py` | Step 3C (`Test Delegee`) | 1. `POST /v1/backoffice/tenants` provisions a new EA tenant, materializes `b2b_saas_default.json` Clean Starter Org Graph (empty collections, zero sample transcripts/CRM accounts/bugs, only `agent-supervisor` enabled, tenant-scoped `pk_<slug>_*` surface keys), wipes bootstrap `usage_events` and `billing_ledger_entries`, credits `initial_tokens` (or `default_starter_tokens` default) via `seed_grant` in `billing_ledger_entries`, creates the Auth0 Organization (`tenants.auth0_org_id`) and initial admin invitation, and writes to `backoffice_audit_log` (requiring `reason`).<br>2. `GET/PATCH /v1/backoffice/signup-settings` updates `default_starter_tokens` and `allow_self_signup` with mandatory `reason`.<br>3. `POST /v1/onboarding/tenant` returns `403` when `allow_self_signup = false` and provisions a tenant with Clean Starter Org Graph + `default_starter_tokens` credit when `allow_self_signup = true`.<br>4. `POST /v1/seed/dogfood` rejects non-`dogfood` tenants with `403`.<br>5. `GET/POST/DELETE /v1/rbac/invitations` and `GET/DELETE /v1/rbac/users` (including `403` for non-admins), plus `PATCH /v1/rbac/groups/{group_id}` normalizing empty/null `idp_group_name` to `None`.<br>6. `DELETE /v1/rbac/users/{user_id}` revokes active `mcp_oauth_grants` and `api_keys` (`revoked_at IS NOT NULL`) and removes `rbac_group_members` and `tenant_users` rows.<br>7. Last-admin lockout protection (`400 Bad Request`) on `DELETE /v1/rbac/users/{user_id}`, `PATCH /v1/rbac/groups/{group_id}`, and `DELETE /v1/rbac/groups/{group_id}` when attempting to remove the last member of `is_tenant_admin = true` groups.<br>8. `GET/POST/PATCH/DELETE /v1/rbac/sso-connections` CRUD and self-service `ticket_url` generation.<br>9. `POST /v1/backoffice/tenants/{tenant_id}/purge` (`purge_tenant`) deletes `tenant_users`, `tenant_invitations`, `tenant_sso_connections`, clears `tenants.auth0_org_id`, and calls `auth0_mgmt.delete_organization(auth0_org_id)`. |
| `services/ui/code/e2e/auth-and-onboarding.spec.ts` | Step 5A (`Test Delegee`) | 1. Zero-click local auto-login (`dev-admin` on `dogfood`) in `services/ui` (`:3000`).<br>2. Header User / Dev Switcher persona switching (`dev-admin` ↔ `alice@dogfood.local`), Sign Out to local Sign-In screen, and one-click Sign In.<br>3. Backoffice (`:3002`) `default_starter_tokens` update, EA tenant creation (`POST /v1/backoffice/tenants` via UI) with pre-filled starter tokens and initial `admin_email` invitation.<br>4. Tenant switching in `services/ui` to the newly created EA tenant, verifying Clean Starter Org Graph (empty collections, non-supervisor agents disabled, exact starter token balance with zero usage debit).<br>5. Customer `Users & Access` member invitations (create & revoke), `idp_group_name` configuration on RBAC groups, and self-service Enterprise SSO connection creation/toggle/deletion.<br>6. Backoffice tenant flag + purge cleanup. |

---

## Existing Tests to Verify

| Test File | Why It Could Break |
|-----------|--------------------|
| `services/api/code/tests/test_mcp_and_api_auth.py` | Exercises `resolve_auth()`, `DevBypassIdentityProvider`, PATs (`aiorg_pat_*`), and MCP OAuth (`aiorg_oat_*`). |
| `services/api/code/tests/test_backoffice.py` | Exercises `require_backoffice_staff`, `backoffice_list_tenants`, `backoffice_get_tenant_detail`, and `backoffice_purge_tenant`. |
| `services/api/code/tests/test_nodes.py` | Exercises `/v1/rbac/groups` CRUD and permission resolution in `nodes.py`. |
| `services/api/code/tests/test_secrets.py` | Exercises `secrets.py` CRUD and attachment where security audit logging is wired. |
| `services/api/code/tests/test_seed.py` | Exercises `seed_dogfood()` and starter graph structure. |
| `services/ui/code/e2e/billing.spec.ts` | Exercises `services/ui` (`:3000`) and `services/backoffice` (`:3002`) with Playwright `page.route` dev header overrides. |
| `services/ui/code/e2e/mcp-and-chat.spec.ts` | Exercises `OAuthConsentDialog` and MCP/Chat flows in `services/ui`. |

---

## Invariant Tests

| Invariant | How It Is Verified |
|-----------|--------------------|
| Implementation delegees never write or edit test files; separate spec-driven test delegees write unit, integration, and Playwright E2E tests from the spec | Enforced by step boundaries in `plan.md`: `Impl Delegee` steps exclude all `tests/*` and `e2e/*` files; `Test Delegee` steps (1C, 2B, 3C, 5A) author all test files. |
| Raw Auth0 secrets and tokens are never committed to `.env` files, git, or application logs (including `aiorg-prod-security-audit`) | Verified in `test_auth0_setup_and_mgmt.py` (asserting `setup_auth0.py` stdout and `security_audit.py` output redact `secret`, `token`, `client_secret`, and `authorization` fields) and by inspecting `.env` files for `dl://` references only. |
| Customer tokens and dev headers are unconditionally rejected on `/v1/backoffice/*`, and every mutating backoffice action requires a non-empty `reason` persisted in `backoffice_audit_log` | Verified in `test_auth0_jwt_and_audit.py` and `test_onboarding_and_rbac_directory.py` / `test_backoffice.py` (asserting `401`/`403` on customer JWTs and `422` when `reason` is empty on `POST /v1/backoffice/tenants` and `PATCH /v1/backoffice/signup-settings`). |
| Every customer `/v1/*` query continues to execute as `app_user` under Postgres RLS with `app.current_tenant_id` set to the resolved tenant | Verified in `test_auth0_setup_and_mgmt.py` and `test_onboarding_and_rbac_directory.py` (cross-tenant RLS isolation assertions on `tenant_users`, `tenant_invitations`, and `tenant_sso_connections`). |
| A tenant can never be left with zero members in tenant-admin groups (`is_tenant_admin = true`) via user removal or group edits | Verified in `test_onboarding_and_rbac_directory.py` (`DELETE /v1/rbac/users/{user_id}`, `PATCH /v1/rbac/groups/{group_id}`, and `DELETE /v1/rbac/groups/{group_id}` returning `400 Bad Request` when attempting to remove the last tenant admin). |
| All UI components in `services/ui` and `services/backoffice` use semantic design tokens and pass `npm run lint` (`oxlint` + `check-tokens.mjs`) | Verified in Steps 4A and 4B via `npm --prefix services/ui/code run lint` and `npm --prefix services/backoffice/code run lint`. |

---

## Test Commands

```bash
# Backend unit & integration tests (inside running api container)
docker compose -f services/docker-compose.dev.yml --env-file devops/local/.env exec -T api \
  pytest tests/test_auth0_setup_and_mgmt.py tests/test_auth0_jwt_and_audit.py \
         tests/test_onboarding_and_rbac_directory.py tests/test_backoffice.py \
         tests/test_mcp_and_api_auth.py tests/test_nodes.py tests/test_secrets.py tests/test_seed.py

# Customer SPA lint & production build
npm --prefix services/ui/code run lint
npm --prefix services/ui/code run build

# Backoffice SPA lint & production build
npm --prefix services/backoffice/code run lint
npm --prefix services/backoffice/code run build

# End-to-end Playwright verification
npx --prefix services/ui/code playwright test e2e/auth-and-onboarding.spec.ts e2e/billing.spec.ts

# Touch-list contract validation
python3 ~/.claude/templates/validate_touch_list.py
```
