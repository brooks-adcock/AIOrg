# Notes

## Branch rename

Renamed `2026-12-09_bdr` → `26_12_09_bdr` to match change-branch convention (`YY_MM_DD_<topic>`).

## Pre-existing WIP on this branch

- `services/website/` and `services/docker-compose.dev.yml` website service were already uncommitted when the change started; they are the dogfood surface for Phase 3.
- `business/marketing/branding/` domain-scan artifacts remain untracked and are out of scope for this change unless later folded in.

## Phased plan (source of truth for implementation order)

1. Schema + docs + API foundation + dogfood seed
2. Tavus SDR handler (sessions, webhook, completion poll, transcript commit)
3. Embed Web Component + website dogfood
4. UI `agent-specialist` node + A/B inspector
5. Worker SKIP LOCKED loop + downstream consumption

## Implementation progress (2026-12-09)

- Change docs written; branch renamed to `26_12_09_bdr`.
- Schema migration + architecture/decisions updated for specialist agents / surfaces / sessions / usage_events.
- FastAPI API: health, seed, embed sessions, webhook, completion poll, agent config/sessions, usage summary.
- `specialist.tavus_sdr` uses Tavus **PAL** API (`/v2/pals`) with `system_prompt` + `default_face_id` (config still calls it `replica_id`).
- Embed script at `/embed/aiorg-sdr.js`; website dogfood page loads it from `VITE_API_BASE_URL`.
- UI: `agent-specialist` token (`--node-agent-specialist`), node label "Specialist Agent", SDR subgraph, inspector Sheet for A/B prompts.
- Worker: SKIP LOCKED via `claim_ready_agent_runs`; failed runs mark transitive pending descendants `blocked_upstream` (LLM executor still TODO).
- Auth0-ready seam: `AUTH_MODE=dev_bypass`, `app_user` RLS, `002_rls_lookups.sql` SECURITY DEFINER resolvers, per-surface embed CORS/rate limit, fail-closed webhooks unless `ALLOW_UNSIGNED_WEBHOOKS=1`.
- Code-review hardening: empty-transcript deferral, session `FOR UPDATE`, bounded duration billing, split DB txns around Tavus HTTP, Pydantic config validation, commit `metadata_patch` + UUIDv7, pytest suite (12 passing).
- Set `TAVUS_API_KEY` in `devops/local/.env` (Dashlane `dl://…` preferred) before live calls.
- `resolve_secrets.sh` uses `dcli read` per `dl://` ref (current `dcli exec -- bash -c` quoting is broken).
- Local Tavus: omit loopback `callback_url`; embed joins via Daily.js on `conversation_url`, auto-POSTs `/complete` on `left-meeting` (manual button remains).
- Existing DB volumes need `002_rls_lookups.sql` applied manually (`psql`); fresh volumes get it via initdb.
- API framework switched from Tornado → FastAPI + uvicorn (Lambda-ready ASGI); see `docs/decisions.md`.
