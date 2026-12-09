# Decision Log

**Branch:** `26_12_09_bdr`
**Created:** `2026-12-09`

## Context

We need a first interactive specialist agent: an Inbound SDR powered by Tavus.io. Prospects start a live video call from an embed on the marketing site; the SDR reads mocked enablement context, qualifies using a configurable methodology, and emits a transcript into a collection that feeds the existing DAG. This also forces the platform abstractions for many future specialist agents (voice support, Slack bots, etc.) and for tenant usage metering/billing.

## Decisions Made

- Rename interactive executor kind from `custom` / "Custom Agent" to `specialist` / "Specialist Agent"; reserve `executor_kind = 'custom'` for future customer-built agents.
- Add `executor_kind = 'specialist'` with `handler_ref` (first handler: `specialist.tavus_sdr`) rather than a one-off Tavus table model.
- Keep Variant A and Variant B inside one node via `agent_versions.config.variants`; each variant's `prompt` doubles as methodology + conversational variation.
- Add `agent_surfaces` (public embed keys) and `agent_sessions` (live interactive correlation) as shared specialist-agent primitives.
- Add append-only `usage_events` shared by LLM runs and specialist sessions; stub `UsageMeter.check_allowance` to always allow for now.
- Platform-managed Tavus API key via Dashlane `dl://` refs in `devops/<env>/.env` (BYOK later via `connector_connections`).
- Wire enablement -> SDR with `triggers_run = false` so feedback loops stay acyclic in `agent_dependencies`.
- Support production Tavus webhooks plus a local-dev `POST /v1/embed/sessions/{id}/complete` poll fallback.
- Build in five phases: schema/API seed -> Tavus handler -> embed/website -> UI inspector -> worker.
- Auth seam: `get_auth_context` on control-plane routes; `AUTH_MODE=dev_bypass` locally (dogfood / `X-Tenant-Slug`), Auth0 later with no route rewrites. `APP_ENV=prod` rejects `dev_bypass`.
- Runtime DB role is `app_user` with RLS; embed/webhook tenant resolution uses narrow `SECURITY DEFINER` helpers (`002_rls_lookups.sql`). Seed uses `ADMIN_DATABASE_URL`.
- Embed CORS is per-surface (`allowed_origins`); empty-transcript completion returns `pending_transcript` without locking out a later webhook.

## Assumptions

- Dogfood tenant + `dev_bypass` is sufficient until Auth0 JWKS lands in `get_auth_context`.
- `services/website` is the dogfood marketing surface on port 3001.

## Implementation notes

- Tavus renamed Persona → **PAL** (`POST /v2/pals`). We map variant `prompt` → `system_prompt` and config `replica_id` → `default_face_id` / conversation `face_id`. Stock dogfood face: `TAVUS_DEFAULT_FACE_ID` (default `r4b03c679d42`).
- Conversation join uses `room_url` (browser) with `conversation_url` as fallback.
- Control plane framework: FastAPI + uvicorn (not Tornado), to match API Gateway → Lambda ASGI deployment.

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| Scope / build sequence | Phased vertical slices (schema → Tavus → embed → UI → worker) |
| Tavus credentials | Platform key in Dashlane; `dl://` in devops env files |
| Usage / billing | Unified `usage_events` ledger; enforcement stubbed |
| Methodology | Configurable; always ship A and B variants per tenant; prompt carries methodology + variation |
| A/B shape | Same specialist node (`agent-specialist`), not two canvas nodes |

## References

- Plan: Tavus SDR Specialist Node (session plan, 2026-12-09)
- `docs/architecture/data_architecture.md`
- `docs/architecture/early_architecture.md`
- `docs/prd/early_thoughts.md`
- `docs/decisions.md`