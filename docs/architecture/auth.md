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
  - `Users & Access` *(tenant-admin gated)*:
    1. **Users:** List tenant members, invite user via email (Auth0 Org invite), deactivate/remove user, assign groups.
    2. **Groups:** Create/rename groups (`Sales`, `Product`, `Engineering`, `Leadership`), set default swimlane permissions (`rbac_swimlane_permissions`), and optionally map an SSO IdP group claim (`idp_group_name`).
    3. **SSO (Auth0):** Configure/test Enterprise SAML/OIDC connection for the tenant's Auth0 Organization and enforce SSO-only login.
  - `Usage & Billing`

---

## 4. Runtime Auth Seam (`services/api/code/aiorg/auth.py`)

`get_auth_context` remains the single FastAPI dependency seam:
- **`AUTH_MODE=dev_bypass` (local only; fail-closed in `APP_ENV=prod`):** Resolves the tenant from `X-Tenant-Slug` (default `dogfood`) and optionally accepts `X-Dev-User-Id` / `X-Dev-Group-Slug` headers so tests and local UI can exercise all 4 permission levels (`minimum | view | edit | admin`) and non-admin vs. admin views without calling Auth0.
- **`AUTH_MODE=auth0` (production):** Verifies the Auth0 RS256 JWT via JWKS, resolves `tenants.id` from the token's `org_id` claim, extracts `sub` (`actor_id`), syncs any mapped `idp_group_name` claims into `rbac_group_members`, and sets `app.current_tenant_id` on the Postgres connection.
