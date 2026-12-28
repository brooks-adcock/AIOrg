# Authentication, Users & Access Architecture

How AIOrg splits responsibilities between **Auth0 Organizations** (authentication, tenant membership, SSO) and **AIOrg Postgres** (tenant-defined groups, swimlane/node RBAC, and admin surfaces).

---

## 1. Boundary: Auth0 vs. AIOrg Postgres

| Concern | Owner | Why |
|---|---|---|
| **Tenant Boundary** | **Auth0 Organization (`org_id`)** ↔ `tenants.id` | Each AIOrg customer tenant maps 1:1 to an Auth0 Organization (`tenants.auth0_org_id`). Every authenticated JWT carries `org_id` and `sub` (`user_id`). |
| **User Invitations & Lifecycle** | **Auth0 Organizations API** (surfaced in AIOrg `Users & Access`) | Tenant admins invite/remove users from `Users & Access`; AIOrg calls the Auth0 Management API to send Organization invitations and manage membership. |
| **Enterprise SSO (SAML / OIDC)** | **Auth0 Organization Connections** | Tenant admins enable or configure Okta, Google Workspace, or Entra ID SSO in `Users & Access` via Auth0 Organization Connections (including self-service SSO tickets). |
| **Custom Tenant Groups (`Sales`, `Execs`, `Engineering`)** | **AIOrg Postgres (`rbac_groups`, `rbac_group_members`)** | Auth0's native Roles are global to the Auth0 instance rather than customer-created per Organization. Storing groups in AIOrg Postgres lets each customer create their own groups freely, while `rbac_groups.idp_group_name` optionally auto-maps IdP group claims from SSO tokens. |
| **Resource RBAC (Swimlanes, Nodes, Admin Views)** | **AIOrg Postgres (`rbac_swimlane_permissions`, `rbac_node_permissions`)** | Fine-grained permissions (`minimum \| view \| edit \| admin`) evaluate inside Postgres against `app.current_tenant_id` under RLS without external authorization round-trips. |

---

## 2. Permission Model

### A. Group-Based Tenant Capabilities (`is_tenant_admin`, `can_manage_secrets`)
Tenant-wide administrative permissions are granted via group membership (`rbac_groups` + `rbac_group_members`), so any number of users can hold them:
- **`is_tenant_admin` (`rbac_groups.is_tenant_admin = true`, default on the built-in `Admins` group):** Grants access to **`Users & Access`** (invite/remove users, create/edit `rbac_groups` and group membership, configure Auth0 Enterprise SSO) and **`Usage & Billing`**, and implies `can_manage_secrets = true`.
- **`can_manage_secrets` (`rbac_groups.can_manage_secrets = true` or `is_tenant_admin = true`):** Grants access to the **`Connection Secrets`** view and full `POST`/`PATCH`/`DELETE /v1/secrets` management. Can be enabled on a dedicated group (e.g. `IT / Security` or `RevOps`) without granting full `Users & Access` org-admin privileges. Users without `can_manage_secrets` receive only a minimal `{id, name, connector_type}` projection from `GET /v1/secrets` so they can bind existing secrets on Connector nodes they can `edit`.

### B. 4-Level Graph & Context RBAC (`minimum | view | edit | admin`)
Groups (`rbac_groups`) can be assigned permissions at two scopes:
1. **Department Swimlane (`rbac_swimlane_permissions`):** Sets the default permission for that group across all nodes (`agents` and `contexts`) in that `department` (`sales`, `marketing`, `cx`, `product`, `engineering`, `operations`).
2. **Individual Node (`rbac_node_permissions`):** Sets an explicit permission for that group on a specific `context` or `agent` node.

**Resolution rule:**
- **More specific wins** per group: if a group has both a swimlane rule and a node rule for node \(N\), the **node rule** overrides the swimlane rule for that group (allowing either tightening a sensitive node to `minimum` or granting a cross-functional group `edit` on one node).
- If a user belongs to multiple groups, their effective permission on node \(N\) is the **highest** resolved permission across their groups (`admin > edit > view > minimum`).

| Level | Canvas Map | Node Drawer (`Configure`, `Status`, `Connections`, `Flags`) | Node `Access` Tab & Lifecycle |
|---|---|---|---|
| **`minimum`** | Sees node card, status dot, and edges on the map | Cannot open internal detail (`Configure`, content, prompt, `Status`, `Flags`) | Read-only / hidden |
| **`view`** | Sees node on the map | Reads `Configure`, `Status`, `Connections`, `Flags`, and full-screen `Expand` | Cannot modify |
| **`edit`** | Sees node on the map | Edits content (`Properties + Markdown Body`), prompts/config, connections, binds existing provider-scoped `Connection Secrets`, and marks `Flags` addressed | Cannot change RBAC or `is_enabled` |
| **`admin`** | Sees node on the map | Full `edit` access | Manages `Access` (node RBAC), `on/off` (`is_enabled`), and archive/delete |

---

## 3. Left-Navigation Layout (`Users & Access`)

`Users & Access` lives in the lower administrative section of the left rail, immediately above `Usage & Billing`:

- **Workspace views (top):**
  - `Operational Map`
  - `Connection Secrets` *(gated by `can_manage_secrets` or `is_tenant_admin`)*
  - `Red Flags`
  - `Accounts & Prospects`
  - `Reports`
- **Admin & tenant settings (below divider):**
  - `Users & Access` *(tenant-admin gated for group CRUD, invitations, SSO, and member removal; all authenticated users see identity + personal MCP/API tabs)* — three in-view tabs (`users-access-view.tsx`):
    1. **Groups & Permissions:** Tenant admins manage `rbac_groups` (including nullable `idp_group_name` for SSO group-claim mapping), swimlane defaults, **team members** (`GET/DELETE /v1/rbac/users`), **invitations** (`GET/POST/DELETE /v1/rbac/invitations`), and **Enterprise SSO connections** (`GET/POST/PATCH/DELETE /v1/rbac/sso-connections`); non-admins see read-only identity + resolved swimlane access.
    2. **MCP Access:** MCP server URL, tenant `mcp_policy` ceiling (admin), personal OAuth grant list/revoke, org-wide grant audit (admin).
    3. **API & Docs:** Tenant `api_policy` ceiling (admin), Personal API Key create/revoke, org-wide key audit (admin), and in-app OpenAPI explorer (`GET /openapi.json`).
  - `Usage & Billing`

---

## 4. Runtime Auth Seam (`services/api/code/aiorg/auth.py`)

### `AuthContext` (frozen dataclass)

| Field | Default | Meaning |
|---|---|---|
| `tenant_id`, `actor_id`, `tenant_slug`, `mode` | — | Resolved tenant + principal |
| `email`, `display_name` | `None` | Directory metadata from JWT claims or dev headers; upserted to `tenant_users` on each session resolution |
| `group_ids`, `group_slugs` | `()` | RBAC group membership |
| `is_admin`, `can_manage_secrets` | `True` in dev bypass | From `rbac_groups` flags (`is_tenant_admin` property aliases `is_admin`) |
| `token_scope` | `'read_write'` | Effective OAuth/PAT scope after tenant policy ceiling (`read_only \| read_write`) |
| `auth_channel` | `'session'` | `'session'` (JWT/dev headers), `'mcp_oauth'`, or `'api_key'` |

### Resolution order (`get_auth_context`)

1. **`Authorization: Bearer …` with `aiorg_mcp_` or `aiorg_pat_` prefix:** `_resolve_aiorg_bearer` hashes the secret and calls `SECURITY DEFINER` resolvers (`resolve_mcp_oauth_grant_by_access_hash`, `resolve_api_key_by_hash`), applies `effective_scope(requested, tenant_policy)`, reloads RBAC membership for `user_id` (falling back to stored `group_slugs` on the grant/key row), and sets `auth_channel` to `mcp_oauth` or `api_key`. Revoked/expired tokens and `disabled` tenant policies fail closed (`401` / `403`).
2. **Otherwise:** `get_identity_provider().resolve(...)`:
   - **`AUTH_MODE=dev_bypass` (local only; fail-closed in `APP_ENV=prod`):** Tenant from `X-Tenant-Slug` (default `dogfood`), user from `X-Dev-User-Id`, optional `X-Dev-Group-Slug`, `X-Dev-Email`, and `X-Dev-Name`. Upserts `tenant_users`, auto-claims pending `tenant_invitations` by email, then loads RBAC membership. Ignores non-AIOrg Bearer tokens.
   - **`AUTH_MODE=auth0` (production):** See **Auth0 JWT verification** below.

`get_auth_context` is **strictly tenant-scoped**: tokens without a resolvable active `org_id` → `403` on tenant `/v1/*` routes.

### `OnboardingPrincipal` (pre-tenant auth)

`get_onboarding_principal` and `get_me_context` authenticate a valid session **without** requiring `org_id`, used only by `POST /v1/onboarding/tenant` and `GET /v1/auth/me`. Org-less Auth0 users receive `needs_onboarding: true` from `/v1/auth/me`; all other `/v1/*` routes keep using `get_auth_context` and fail closed when `org_id` is missing.

### Auth0 JWT verification (`Auth0IdentityProvider.resolve`)

Production customer sessions (`AUTH_MODE=auth0`, audience `AUTH0_AUDIENCE`):

1. **`Authorization: Bearer <jwt>`** (not `aiorg_pat_*` / `aiorg_mcp_*`).
2. **RS256 verify** via cached `PyJWKClient` against `https://{AUTH0_DOMAIN}/.well-known/jwks.json`, checking `iss`, `aud`, and `exp`. Failures → `401` + `emit_security_audit("auth.jwt_invalid", outcome="denied")`.
3. Extract `sub` → `actor_id`; `email` / `name` from standard or namespaced claims (`https://aiorg.ceptionlabs.ai/email`, `.../name`); `org_id`; IdP `groups` from `groups` or `https://aiorg.ceptionlabs.ai/groups`.
4. **`resolve_tenant_by_auth0_org_id(org_id)`** (`SECURITY DEFINER`). Unknown org → `403`; `tenants.status != 'active'` → `403` (`auth.tenant_suspended`).
5. Under tenant RLS: **upsert `tenant_users`** (`last_seen_at`, reject `status = 'suspended'` with `403`).
6. **Auto-claim invitations:** pending `tenant_invitations` matching verified `email` insert `rbac_group_members` for each `group_ids` entry and mark invitation `accepted`.
7. **IdP group sync** (when JWT carries a `groups` list): for `rbac_groups` with non-empty `idp_group_name`, add/remove `rbac_group_members` to match the claim; groups with `idp_group_name IS NULL` are untouched (manual assignments preserved).
8. Load effective `group_ids`, `is_admin`, and `can_manage_secrets`; return `AuthContext` with `mode="auth0"`.

Post-Login Action (`scripts/setup_auth0.py` → `aiorg-enrich-token-claims`) stamps namespaced `email`, `email_verified`, `name`, and `groups` onto access tokens because Auth0 omits profile claims on custom API audiences by default.

### One-time Auth0 bootstrap (`scripts/setup_auth0.py`)

Host-side idempotent setup (modelled on `scripts/setup_stripe_sandbox.py`), run with Dashlane-resolved Management credentials:

`eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_auth0.py`

Reconciles Customer API (`https://api.aiorg.ceptionlabs.ai`) and Backoffice API (`aiorg-backoffice`) resource servers, Customer and Backoffice SPA applications (prod + localhost callback/web-origin URLs), Post-Login Action bound to `post-login`, EA `disable_signup` on `Username-Password-Authentication`, and starter `dogfood` Auth0 Organization (syncing `tenants.auth0_org_id` when `DATABASE_URL` is reachable). Emits a single non-secret JSON summary to stdout.

Runtime Management API calls (`aiorg/auth0_mgmt.py`) cover Organization create/delete, invitations, members, Enterprise SSO connections, and `sync_self_signup_policy` when Backoffice toggles `allow_self_signup`. When Management credentials are unset locally, deterministic synthetic IDs (`org_local_<slug>`, etc.) keep flows testable without network I/O.

### User removal, last-admin lockout & credential revocation

- **`DELETE /v1/rbac/users/{user_id}`** (tenant admin): before removal, verifies at least one distinct user remains in an `is_tenant_admin = true` group; otherwise `400` (`Cannot remove the last tenant administrator`). On success: Auth0 Organization member removal (when `auth0_org_id` present), delete `rbac_group_members` + `tenant_users`, set `revoked_at = now()` on all active `mcp_oauth_grants` and `api_keys` for that user in the tenant.
- **Group mutations** (`PATCH/DELETE /v1/rbac/groups/{group_id}`): same last-admin guard when demoting/deleting admin groups or replacing admin group membership.

### Self-service Enterprise SSO

Tenant admins manage `tenant_sso_connections` via `/v1/rbac/sso-connections` (strategies: `oidc`, `samlp`, `waad`, `google-apps`, `okta`). Creation calls Auth0 Organization Connections (direct options or self-service `ticket_url`). Connection lifecycle changes emit `rbac.sso_connection.*` security audit events.

### Structured security audit logging (`aiorg/security_audit.py`)

`logging.getLogger("aiorg.security_audit")` emits PII-safe JSON lines (`log_group = "aiorg-prod-security-audit"`) with `event_type`, `tenant_id`, `actor_id`, `ip_address`, `outcome` (`success` | `denied` | `failure`), and redacted `detail`. Wired for auth failures, RBAC group/invitation/user/SSO mutations, secret CRUD, MCP/PAT issuance, and backoffice writes (alongside `backoffice_audit_log`).

### Customer & Backoffice SPA runtime

Both `services/ui` and `services/backoffice` use **`@auth0/auth0-react`** when `AUTH_MODE=auth0` / `VITE_BACKOFFICE_AUTH_MODE=auth0` (Universal Login, PKCE, `getAccessTokenSilently`, Organization `?invitation` + `?organization` forwarding).

**`AUTH_MODE=dev_bypass` (local default):** zero-click auto-login (`dev-admin` on `dogfood` in the customer SPA; `brooks@ceptionlabs.ai` in backoffice) plus a header **User / Dev Switcher** (`AppShell` / backoffice header) that lists personas and tenants from `GET /v1/auth/dev-personas` (`404` in `auth0` mode), switches `X-Tenant-Slug` / `X-Dev-*` headers via a scoped `window.fetch` / `apiFetch` wrapper, invalidates TanStack Query caches, and supports one-click sign-out/sign-in for local gate testing.

### Read-only token write guard (REST only)

When `token_scope == 'read_only'`, `get_auth_context` rejects mutating HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`) on paths under `/v1/*` with `403` — **except** `POST /mcp` (Streamable HTTP JSON-RPC), which remains available for read tools and blocked at the tool layer for `mode = write` tools.

### Tier 2 — MCP OAuth 2.1 + PKCE (`S256`)

Public metadata: `GET /.well-known/oauth-protected-resource` (`resource = {PUBLIC_API_BASE_URL}/mcp`) and `GET /.well-known/oauth-authorization-server` (authorization, token, registration endpoints).

| Step | Behavior |
|---|---|
| **Dynamic registration** | `POST /v1/oauth/register` → `mcp_oauth_clients` row; `token_endpoint_auth_method: none` |
| **Authorization** | `GET /v1/oauth/authorize` **302 redirects** to `{PUBLIC_UI_BASE_URL}/?oauth_authorize=1&…` (consent UI). User approves via `POST /v1/oauth/authorize` (session auth) → one-time `code` stored hashed in `mcp_oauth_codes` (5-minute TTL, PKCE challenge stored). |
| **Token** | `POST /v1/oauth/token` with `grant_type=authorization_code` (`code`, `client_id`, `redirect_uri`, `code_verifier`) or `refresh_token` (`refresh_token`, optional `client_id`). Returns `access_token` (`aiorg_mcp_…`, 1h), `refresh_token` (`aiorg_mcpr_…`), `scope`, `grant_id`. |
| **Consent metadata** | `GET /v1/oauth/authorize-info` (session auth) exposes `allowed_scopes` derived from `tenants.mcp_policy` (`disabled` → none; `read_only` → `read_only` only). |

Tenant policy `effective_scope`: `disabled` raises `PermissionError`; `read_only` forces `read_only` regardless of requested scope; `read_write` honors requested `read_only` or `read_write`.

At `/mcp`, if `mcp_policy == 'read_only'` and the grant requested `read_write`, the handler **downgrades** `auth_ctx.token_scope` to `read_only` (write tools still fail at execution). `mcp_policy == 'disabled'` → `403` before JSON-RPC dispatch.

### Tier 2 — Personal API Keys (`aiorg_pat_…`)

Issued per user via `POST /v1/access/api-keys` (plaintext returned once). Stored hashed in `api_keys`; bearer resolution mirrors MCP grants with `api_policy` ceiling. Revocation and org-wide audit mirror MCP grants (`scope=mine|all` query).

### Tenant access policy administration

Tenant admins `PATCH /v1/access/policies` with optional `mcp_policy` and/or `api_policy` (`disabled | read_only | read_write`). Persisted via `update_tenant_access_policies` under RLS.

### CRM & Reports RBAC (collection swimlanes)

REST CRM routes call `crm.require_crm_permission(conn, auth, collection=…, required=view|edit)`, resolving effective node permission on the top-level `Accounts`, `Opportunities`, or `Contacts` collection context (fallback: `sales` swimlane default).

Reports call `reports.require_report_permission`: `pipeline-forecast` and `pricing-insights` require opportunities `view`; `upcoming-renewals` and `account-health` require accounts `view`; `revenue-impact` requires both accounts and opportunities `view`.

### UI redirect target

`PUBLIC_UI_BASE_URL` (default `http://localhost:3000`) is the base for OAuth authorization redirects and the mounted `OAuthConsentDialog` (`oauth_authorize=1` query params).

---

## 5. Ception Labs Backoffice Staff Auth (`aiorg/backoffice_auth.py`)

The standalone **`services/backoffice`** SPA (`http://localhost:3002`, `https://backoffice.aiorg.ceptionlabs.ai`) calls **`/v1/backoffice/*`** only. These routes use a **disjoint** FastAPI dependency, **`require_backoffice_staff`**, that never shares customer session resolution with `get_auth_context`.

### `BackofficeStaffContext`

Resolved staff principal: `email`, `display_name`, `role`, plus request `ip_address` and `request_id` for audit correlation.

### Verification pipeline

1. **`Origin` allowlist:** When an `Origin` header is present, it must match `http://localhost:3002`, `http://127.0.0.1:3002`, or `https://backoffice.aiorg.ceptionlabs.ai` (overridable via `BACKOFFICE_ALLOWED_ORIGINS`). Other browser origins → **`403`** (`Origin not allowed on /v1/backoffice/*`).
2. **Unconditional rejection of customer credentials:**
   - Bearer tokens with prefix `aiorg_pat_…` or `aiorg_mcp_…` → **`403`** (`Customer tokens are forbidden on /v1/backoffice/*`).
   - Customer Auth0 app JWTs (wrong `aud`, typically the main `app` audience) → **`403`** with the same message via `jwt.InvalidAudienceError` handling.
   - Local dev customer headers `X-Dev-User-Id` / `X-Dev-Group-Slug` → **`403`** (`Customer auth headers are forbidden on /v1/backoffice/*`).
3. **Staff identity:**
   - **Production / `AUTH_MODE=auth0`:** `Authorization: Bearer <Auth0 RS256 JWT>` with **`aud: aiorg-backoffice`** (`BACKOFFICE_AUTH0_AUDIENCE`, default `aiorg-backoffice`). Email claim required.
   - **Local `AUTH_MODE=dev_bypass`:** `X-Backoffice-Staff: <email>` or dev staff bearer `bo_dev_<email>` (customer `Bearer` tokens are still rejected).
4. **`BACKOFFICE_STAFF_ALLOWLIST`:** Normalized email must appear in the comma-separated env allowlist (default `brooks@ceptionlabs.ai,dev-staff`). Mismatch → **`403`** (`Principal is not in BACKOFFICE_STAFF_ALLOWLIST`).
5. **`backoffice_verify_staff()`:** `SECURITY DEFINER` lookup in `backoffice_staff`; inactive or missing row → **`403`** (`Backoffice staff account is not active`).

Customer routes continue to run as Postgres `app_user` with RLS. Backoffice cross-tenant queries and mutations use dedicated **`SECURITY DEFINER`** functions only.

### Mutation audit invariants

Every backoffice write (rate edit, margin change, token adjustment, tenant flag/restore/purge) requires a non-empty **`reason`** in the JSON body. Handlers record immutable **before/after** state in **`backoffice_audit_log`** and emit structured security audit events to **`aiorg-prod-security-audit`** (per `docs/devops_plan.md` §13.1.1).

### Future: edge CIDR allowlisting

**`BACKOFFICE_ALLOWED_CIDRS`** (VPN / zero-trust egress filtering at the edge) is documented as a **future todo**; staff auth and origin allowlisting are enforced in the API today.
