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
  - `Users & Access` *(tenant-admin gated for group CRUD; all authenticated users see identity + personal MCP/API tabs)* — three in-view tabs (`users-access-view.tsx`):
    1. **Groups & Permissions:** Tenant admins manage `rbac_groups`, members, and `rbac_swimlane_permissions`; non-admins see read-only identity + resolved swimlane access.
    2. **MCP Access:** MCP server URL, tenant `mcp_policy` ceiling (admin), personal OAuth grant list/revoke, org-wide grant audit (admin).
    3. **API & Docs:** Tenant `api_policy` ceiling (admin), Personal API Key create/revoke, org-wide key audit (admin), and in-app OpenAPI explorer (`GET /openapi.json`).
  - Auth0-backed **Users / SSO** flows (invite, Enterprise connections) remain planned on this surface; shipped UI focuses on Postgres RBAC + external access tokens.
  - `Usage & Billing`

---

## 4. Runtime Auth Seam (`services/api/code/aiorg/auth.py`)

### `AuthContext` (frozen dataclass)

| Field | Default | Meaning |
|---|---|---|
| `tenant_id`, `actor_id`, `tenant_slug`, `mode` | — | Resolved tenant + principal |
| `group_ids`, `group_slugs` | `()` | RBAC group membership |
| `is_admin`, `can_manage_secrets` | `True` in dev bypass | From `rbac_groups` flags |
| `token_scope` | `'read_write'` | Effective OAuth/PAT scope after tenant policy ceiling (`read_only \| read_write`) |
| `auth_channel` | `'session'` | `'session'` (JWT/dev headers), `'mcp_oauth'`, or `'api_key'` |

### Resolution order (`get_auth_context`)

1. **`Authorization: Bearer …` with `aiorg_mcp_` or `aiorg_pat_` prefix:** `_resolve_aiorg_bearer` hashes the secret and calls `SECURITY DEFINER` resolvers (`resolve_mcp_oauth_grant_by_access_hash`, `resolve_api_key_by_hash`), applies `effective_scope(requested, tenant_policy)`, reloads RBAC membership for `user_id` (falling back to stored `group_slugs` on the grant/key row), and sets `auth_channel` to `mcp_oauth` or `api_key`. Revoked/expired tokens and `disabled` tenant policies fail closed (`401` / `403`).
2. **Otherwise:** `get_identity_provider().resolve(...)`:
   - **`AUTH_MODE=dev_bypass` (local only; fail-closed in `APP_ENV=prod`):** Tenant from `X-Tenant-Slug` (default `dogfood`), user from `X-Dev-User-Id`, optional `X-Dev-Group-Slug` override. Ignores non-AIOrg Bearer tokens.
   - **`AUTH_MODE=auth0` (production):** Verifies Auth0 RS256 JWT via JWKS, resolves `tenants.id` from `org_id`, `sub` → `actor_id`, syncs mapped IdP groups into `rbac_group_members`.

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
