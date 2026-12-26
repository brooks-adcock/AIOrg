# Implementation Notes — `26_12_25_billing`

## Status

- Cherry-picked `origin/2026-12-24_devop` (`104bf21` and `af3be4b`, adding `docs/devops_plan.md`) onto `26_12_25_billing`.
- Initial Stripe Usage & Billing PRD, approach, plan, testing plan, distillation, and contract are drafted in `docs/changes/26_12_25_billing/`.
- Expanding scope in planning to cover the **Ception Labs Platform Admin API and Admin UI** alongside Tenant Usage & Billing.

## Platform Admin Requirements (User Directives)

1. **Access Control:** The Platform Admin system (`Admin API` + `Admin UI`) is available strictly to authorized Ception Labs employees (solely Brooks for the foreseeable future), separate from customer Tenant Admins (`is_admin`).
2. **Rate & Margin Controls (Global Defaults + Per-Tenant Overrides):**
   - Control token and unit rates for:
     - Normal LLM nodes (`claude-sonnet-4-6`, `claude-opus-4-6`, `gemini-2.5-pro`, `gemini-2.5-flash`, chat turns, MCP tool calls)
     - Special nodes (`Agent Supervisor`, specialist agents)
     - Tavus conversational video (`video_seconds`)
     - Documents (document commits, storage, embeddings)
   - Platform-wide general settings with per-tenant overrides.
3. **Platform Reporting & Financial/Cloud Insight:**
   - Reporting across revenue (prepaid cash collected vs. earned consumption revenue), gross profit & margin, direct provider cost (COGS), usage telemetry, and AWS billing insight (`Project=aiorg` in account `371544405947`).
4. **DevOps Plan Alignment (`docs/devops_plan.md`):**
   - Connects with the private/internal admin API requirements in `docs/devops_plan.md` (§8.4 AWS cost guardrails, §9.5 tenant flag/restore/purge, §9.6 deferred individual DSAR, §13.1.1 security audit log).

## Open Questions (Pending User Decisions)

1. **Admin UI Surface & Employee Auth (`is_platform_admin`):**
   - Should the Platform Admin UI live inside `services/ui` as a nav view visible only when `is_platform_admin = true`, or on a separate `/admin` route / SPA host?
   - Should employee authorization be backed by `PLATFORM_ADMIN_ALLOWLIST` (email/subject allowlist) + a `platform_admins` table (with dev-bypass header support locally), or env-only?
2. **Rate Card & Document Metering Model:**
   - Should global defaults and per-tenant overrides store **provider unit cost + target margin %** (with optional explicit sell-rate override), or **explicit sell rates** only?
   - How should **documents** be metered and billed: per document version commit, per stored KB/MB, per embedding token, or a combination?
3. **`docs/devops_plan.md` Admin Operations Scope in This Change:**
   - Should this change include §9.5 tenant lifecycle operations (flag for deletion, restore, immediate purge override) and manual tenant credit adjustments alongside rate controls, financial/usage reporting, and AWS Cost Explorer / Budgets insight?
