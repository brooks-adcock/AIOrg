# Distillation

**Branch:** `26_12_09_bdr`

## What this change builds

Reusable **specialist agent** platform primitives, first instance **Tavus Inbound SDR** with built-in A/B variants, embed widget on `services/website`, unified `usage_events` metering (enforcement stubbed), and graph UI support.

## Read first

- `docs/decisions.md` (do not revisit settled decisions)
- `docs/architecture/data_architecture.md` (schema + wave propagation)
- This change's `change_contract.json` and `decision_log.md`

## Core model deltas

- `agent_versions.executor_kind` gains `'specialist'`; `handler_ref` e.g. `specialist.tavus_sdr` (`'custom'` reserved for future customer-built agents)
- `agent_version_sources.slot_name` (e.g. `enablement_context`); enablement edge uses `triggers_run=false`
- New tables: `agent_surfaces`, `agent_sessions`, `usage_events`
- A/B lives in `agent_versions.config.variants.{A,B}` (`label`, `weight`, `prompt`, `replica_id`, `greeting`)
- Secrets: `TAVUS_API_KEY=dl://...` in `devops/<env>/.env`

## Flow

Embed key → `POST /v1/embed/sessions` → pick A/B, pin enablement version → Tavus conversation → webhook or `/complete` poll → commit transcript child under `raw/prospect-calls` → wave mark downstream → `usage_events` for `video_seconds`

## Phases

1. Migration + FastAPI API + seed — done
2. Tavus handler + endpoints — done (needs `TAVUS_API_KEY` for live calls)
3. `<aiorg-sdr>` embed + website — done
4. UI agent-specialist + inspector — done
5. Worker loop — claim via SECURITY DEFINER + `blocked_upstream` on failure; LLM executor still TODO
6. Auth/RLS seam + code-review hardening + pytest — done (`AUTH_MODE=dev_bypass`, `app_user`, `002_rls_lookups.sql`)

## Dogfood seed paths

- Document: `sales/sdr-enablement`
- Collection: `raw/prospect-calls`
- Agent slug: `inbound-sdr` (`specialist.tavus_sdr`)
- Surface embed key: `pk_dogfood_inbound_sdr` (localhost:3001)

## Key endpoints

- `GET /healthz`
- `POST /v1/seed/dogfood`
- `POST /v1/embed/sessions` `{embed_key, variant?}`
- `POST /v1/embed/sessions/{id}/complete`
- `POST /v1/webhooks/tavus`
- `GET|PUT /v1/agents/{id}/config`
- `GET /v1/usage/summary?tenant=dogfood`
- Static: `/embed/aiorg-sdr.js`
