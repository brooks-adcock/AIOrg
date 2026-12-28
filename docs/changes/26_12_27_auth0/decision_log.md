# Decision Log

**Branch:** `26_12_27_auth0`
**Created:** `2026-12-27`

## Context

AIOrg needs end-to-end Auth0 authentication, one-time automated Auth0 tenant setup from Dashlane root credentials, Early Access (EA) tenant provisioning with public self-signup disabled initially (and toggleable post-EA), customer `Users & Access` user invitations and Enterprise SSO, and a simple zero-click local login experience (`AUTH_MODE=dev_bypass`) as the final step before production deployment.

## Architecture Review Decisions (2026-12-27)

1. **Align SQL Column, Token Prefix & Backoffice Purge Function/Route Names with Migrations `010`–`012` (`F1`):**
   - **Context:** `plan.md` and `approach.md` referenced `api_keys.created_by`, `platform_billing_settings.singleton = true`, `aiorg_oat_*` / `resolve_auth()`, and `backoffice_purge_tenant` / `DELETE /v1/backoffice/tenants/{id}`, which do not match `010_mcp_api_access_and_chat.sql` (`api_keys.user_id`, `aiorg_mcp_`), `011_usage_and_billing.sql` (`platform_billing_settings.id = true`), or `012_backoffice_functions.sql` (`backoffice_mark_tenant_purged`, `POST /v1/backoffice/tenants/{tenant_id}/purge`).
   - **Decision:** Use `api_keys.user_id`, `platform_billing_settings.id = true`, `aiorg_mcp_` / `_resolve_aiorg_bearer`, and extend `backoffice_list_tenants()`, `backoffice_get_tenant_detail(uuid)`, and `backoffice_mark_tenant_purged(uuid)` in `013_auth0_and_tenant_onboarding.sql`.
   - **Consequences:** Eliminates runtime `UndefinedColumn` errors and ensures tenant purge (`POST /v1/backoffice/tenants/{tenant_id}/purge`) cleans up `tenant_users`, `tenant_invitations`, `tenant_sso_connections`, and `tenants.auth0_org_id`.
2. **Preserve `AuthContext` Field Contract & Isolate Pre-Tenant Onboarding Auth Dependency (`F2`):**
   - **Context:** Existing modules read `auth.is_admin`, `auth.group_ids`, and `auth.group_slugs`, while `POST /v1/onboarding/tenant` and `GET /v1/auth/me` must authenticate a valid RS256 JWT even before the user belongs to an Auth0 Organization (`org_id` absent) without allowing org-less tokens onto tenant-scoped `/v1/*` routes.
   - **Decision:** Keep all existing `AuthContext` fields intact (adding `email`, `display_name`, and an `is_tenant_admin` property alias), keep `get_auth_context` strictly tenant-scoped (rejecting missing/unknown `org_id` with `403`), and provide `get_onboarding_principal` / `get_me_context` in `services/api/code/aiorg/auth.py` exclusively for `POST /v1/onboarding/tenant` and `GET /v1/auth/me`.
   - **Consequences:** Zero breaking changes to existing `AuthContext` consumers and fail-closed tenant isolation on all `/v1/*` routes.
3. **Normalize Nullable `rbac_groups.idp_group_name` on Group Create/Patch (`F3`):**
   - **Context:** `nodes.py:patch_rbac_group` ignored `None` values (`if field in body and body[field] is not None`) and stored empty string `""` when an empty text input was submitted, which would cause `Auth0IdentityProvider`'s IdP group sync (`where idp_group_name is not null`) to treat unmapped groups as mapped to `""` and remove their members on SSO login.
   - **Decision:** Normalize `idp_group_name = (str(raw).strip() or None) if raw is not None else None` in `create_rbac_group` and `patch_rbac_group` (allowing `PATCH` to set `NULL`) and filter `nullif(trim(idp_group_name), '') is not null` during IdP group reconciliation.
   - **Consequences:** Admins can cleanly bind and unbind IdP group claims in `Users & Access` without empty strings corrupting manual group memberships.
4. **Apply Starter Token Credit (`grant_tenant_starter_tokens`) Once After `materialize_starter_graph` & Deduplicate Backoffice Audit Logging (`F4`):**
   - **Context:** `commit.commit_document` records usage debits while seeding starter guidance/documents in `materialize_starter_graph`, and `services/api/code/aiorg/backoffice.py` already provides `record_audit_event`.
   - **Decision:** Create the `tenants` row with `token_balance = 0`, run `materialize_starter_graph` (reusing `seed.py` helpers and wiping bootstrap `usage_events`, `billing_ledger_entries`, and `agent_runs`), then call `grant_tenant_starter_tokens` once to set `token_balance` and insert the single `'seed_grant'` ledger row, and record Backoffice audit entries via `backoffice.record_audit_event`.
   - **Consequences:** Clean single `seed_grant` ledger entry with zero bootstrap usage burn and no duplicate `backoffice_audit_log` rows.
5. **Invalidate SPA Queries on Persona/Tenant Switch & Keep `actor_id` Optional in `secrets.py` (`F5`):**
   - **Context:** `App.tsx` fetched `/v1/rbac/me` only once on mount and `test_secrets.py` calls `secrets.create_secret` / `update_secret` / `delete_secret` without `actor_id`.
   - **Decision:** Invalidate TanStack Query caches and re-fetch `/v1/rbac/me` + `/v1/auth/me` whenever the active persona or tenant changes in `services/ui`, default `DevBypassIdentityProvider` email without doubling `@domain` when `actor_id` already contains `@`, and keep `actor_id: str | None = None` optional in `secrets.py` (passing `actor_id=auth.actor_id` from `handlers/secrets.py`).
   - **Consequences:** Immediate UI permission/canvas updates on persona or tenant switch and full backward compatibility with `test_secrets.py`.
6. **Standard Auth0 SDK (`@auth0/auth0-react`), Namespaced Action Claims, Invitation Handoff & Self-Signup Management API Sync (`F6`):**
   - **Context:** Hand-rolling PKCE in the SPAs, setting un-namespaced `email`/`name` claims in `api.accessToken.setCustomClaim`, omitting `initiate_login_uri` + `?invitation` forwarding, and omitting Auth0 Management API updates on `allow_self_signup` / `POST /v1/onboarding/tenant` deviated from standard Auth0 practice.
   - **Decision:** Use `@auth0/auth0-react` (`^2.32.0`) in `services/ui` and `services/backoffice`; set only namespaced custom claims (`https://aiorg.ceptionlabs.ai/email`, `.../email_verified`, `.../name`, `.../groups`) in `aiorg-enrich-token-claims`; configure `initiate_login_uri` on the SPA clients and forward `?invitation` & `?organization` to `loginWithRedirect`; and add `sync_self_signup_policy` + `add_organization_members` in `auth0_mgmt.py` wired to `PATCH /v1/backoffice/signup-settings` and `POST /v1/onboarding/tenant`.
   - **Consequences:** 100% standard Auth0 integration across setup, token enrichment, Organization invitations, and self-service onboarding.

## Grooming Decisions (2026-12-27)

1. **Declarative Starter Graph Blueprints (`services/api/code/aiorg/blueprints/*.json`) + `blueprint_slug` Materializer:**
   - **Context:** Keeping the starter graph hardcoded inside the 3,900-line `services/api/code/aiorg/seed.py` tangles starter topology with dogfood fixture data and makes evolving the graph or offering multiple starter templates at tenant creation brittle.
   - **Decision:** Extract the clean starter topology (starter contexts, guidance markdown, agents, edges, and default RBAC groups) into versioned JSON blueprint files under `services/api/code/aiorg/blueprints/` (starting with `b2b_saas_default.json`) with a compact materializer in `services/api/code/aiorg/blueprints/__init__.py` (`list_blueprints()`, `load_blueprint()`, `materialize_starter_graph(conn, *, tenant_id, tenant_slug, blueprint_slug="b2b_saas_default", initial_admin_user_id=None)`), re-exported as `seed_tenant_starter_graph` in `seed.py`. Both `POST /v1/backoffice/tenants` and `POST /v1/onboarding/tenant` accept an optional `blueprint_slug` (default `"b2b_saas_default"`), and `GET /v1/backoffice/signup-settings` / `GET /v1/auth/config` expose `available_blueprints`.

## Decisions Made (PRD — 2026-12-27)

1. **EA Tenant Provisioning in Backoffice + Post-EA `allow_self_signup` Toggle:**
   - During Early Access, public self-signup is disabled (`allow_self_signup = false` on `platform_billing_settings` and `disable_signup = true` on the Auth0 database connection).
   - Ception Labs staff provision EA customer tenants directly from `services/backoffice` (`Tenants & Lifecycle` tab → `POST /v1/backoffice/tenants`), which creates the `tenants` row, seeds a Clean Starter Org Graph, credits starter AIOrg Tokens through the normal credit ledger mechanism, creates the Auth0 Organization (`tenants.auth0_org_id`), and sends the initial Tenant Admin an Auth0 Organization invitation pre-assigned to `admins`.
   - Toggling `allow_self_signup = true` in Backoffice post-EA enables self-service signup and `POST /v1/onboarding/tenant` without code changes.
2. **Configurable `default_starter_tokens` Applied via Standard Credit Ledger:**
   - `platform_billing_settings.default_starter_tokens` (default `1,000,000 AIOrg Tokens` = `$100.00`) is configurable in `services/backoffice` with mandatory `reason` audit logging.
   - New tenant provisioning wipes any bootstrap `usage_events` / `billing_ledger_entries` generated while seeding starter guidance docs, then credits the starter token amount (defaulting to `default_starter_tokens`, overridable per tenant in Backoffice) through the standard credit/ledger mechanism (`billing_ledger_entries`).
3. **Clean Starter Org Graph for New Tenants (`seed_tenant_starter_graph`):**
   - Newly provisioned customer tenants receive the standard AIOrg departments, default RBAC groups (`admins`, `security-it`, plus the 6 department groups), node templates, starter nodes/wiring, guidance templates, and `Agent Supervisor`, with **empty collections** (no dogfood sample transcripts, CRM deals, or bugs) and all non-supervisor agents starting `is_enabled = false`.
   - `POST /v1/seed/dogfood` and `org-graph.tsx` auto-seeding are restricted to the `dogfood` tenant only.
4. **Full Customer `Users & Access` Scope (Invitations, Member Management & Enterprise SSO):**
   - Include both Tenant Admin user invitations/member removal (`tenant_invitations`, `tenant_users`, Auth0 Organization invitations/members API, and automatic MCP/PAT token revocation on removal) and self-service Enterprise SSO connection management (`tenant_sso_connections`, Auth0 Organization Connections / self-service SSO tickets, and `rbac_groups.idp_group_name` claim sync) in this change.
5. **Zero-Click Local Login with Header Switcher (`AUTH_MODE=dev_bypass`):**
   - Keep `AUTH_MODE=dev_bypass` as the local default in `devops/local/.env` with zero-click auto-login (`dev-admin` on `dogfood` in `services/ui`, `brooks@ceptionlabs.ai` in `services/backoffice`), and add a compact **User / Dev Switcher** in the header to switch local personas/groups, switch tenants, or sign out/in with one click.

## Assumptions

- Root Auth0 Management credentials (`AUTH0_DOMAIN`, `AUTH0_MGMT_CLIENT_ID`, `AUTH0_MGMT_CLIENT_SECRET`) are stored in Dashlane and referenced via `dl://...` in `devops/local/.env` and `devops/prod/.env`.

## Open Questions

| Question | Raised in | Status |
|----------|-----------|--------|

## Open Questions Resolved

| Question | Answer | Resolved in |
|----------|--------|-------------|
| How should EA customer account enablement and the post-EA self-signup transition work? | Provision EA tenants + initial admin invite from Backoffice (`Tenants & Lifecycle`), and gate post-EA self-signup behind a Backoffice `allow_self_signup` toggle. | `prd.md` |
| Should customer `Users & Access` include only user invitations/member management or also self-service Enterprise SSO UI? | Include both user invitations/member management AND self-service Enterprise SSO UI + `idp_group_name` mapping in this change. | `prd.md` |
| What should simple local login (`AUTH_MODE=dev_bypass`) look like? | Zero-click auto-login as `dev-admin`, plus a header switcher to change persona/tenant or sign out. | `prd.md` |
| What initial canvas state should newly provisioned customer tenants receive? | Clean Starter Org Graph (standard nodes/wiring/guidance + default RBAC groups, empty collections, non-supervisor agents off). | `prd.md` |
| What initial AIOrg Token balance should newly provisioned tenants receive? | Configurable `default_starter_tokens` in Backoffice, applied after starter graph seeding through the normal credit/ledger mechanism. | `prd.md` |

## References

- `docs/architecture/auth.md`
- `docs/decisions.md` (`get_auth_context` / Auth0 JWKS later)
- `docs/devops_plan.md` (`AUTH_MODE=auth0` in prod, §9.5 tenant purge, §13.1.1 security audit log)
