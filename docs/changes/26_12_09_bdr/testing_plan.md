# Testing Plan

**Branch:** `26_12_09_bdr`
**Created:** `2026-12-09`

## New Tests to Write

| Test File | Test Name | Description | Status |
|-----------|-----------|-------------|--------|
| `services/api/code/tests/test_usage_meter.py` | `test_record_inserts_usage_event` | Stub meter writes `usage_events` rows | done |
| `services/api/code/tests/test_usage_meter.py` | duration fallback caps | Duration never exceeds `max_duration_sec` | done |
| `services/api/code/tests/test_variant_routing.py` | weighted / override / validation | A/B weights, `?variant=`, reject all-zero weights | done |
| `services/api/code/tests/test_commit_transcript.py` | empty + idempotent + RLS | Empty transcript defers; duplicate complete idempotent; cross-tenant RLS | done |
| `services/api/code/tests/test_seed.py` | `test_dogfood_seed_idempotent` | Re-running seed does not duplicate; enablement edge `triggers_run=false` | done |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| None prior | API/worker/UI scaffolds had no automated suite before this change |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| Secrets never committed as raw values | Grep devops env for non-`dl://` Tavus secrets; resolve via `resolve_secrets.sh` |
| ACID context commit | Unit/integration: blob + version + wave mark share one transaction; failure rolls back |
| Enablement edge does not create dependency cycle | Seed test asserts `triggers_run=false` |
| UI tokens only | `npm run lint` (`check-tokens.mjs`) in `services/ui/code` |
| RLS under `app_user` | `test_commit_transcript` cross-tenant read blocked |

## Edge Cases

- [x] Embed request with disallowed Origin is rejected (POST 403)
- [ ] `UsageMeter.check_allowance` false path returns 402/429 without creating Tavus conversation (stub later can flip)
- [x] Webhook and completion poll for the same conversation_id are idempotent
- [ ] Missing/empty enablement context version fails session creation cleanly
- [x] Variant override `?variant=C` is rejected
- [x] Empty transcript returns `pending_transcript` and does not lock out later webhook
- [x] Unsigned webhooks reject when `ALLOW_UNSIGNED_WEBHOOKS=0` and secret empty

## Manual Testing Checklist

- [x] `./dev_build.sh api db worker && ./dev_start.sh` — migration helpers + seed succeed
- [ ] `http://localhost:3001` — start Variant A call, hang up; transcript lands in `raw/prospect-calls` (needs `TAVUS_API_KEY`)
- [ ] Force Variant B via query/override; confirm metadata.variant and usage_events
- [x] Graph UI lint/build; inspector error parsing uses `detail \|\| error`
- [x] `npm run lint` and `npm run build` pass in `services/ui/code`; website `npm run build` passes
- [x] `docker exec aiorg-api-1 pytest -q /app/code/tests` — 12 passed
- [x] `/healthz` 200; embed CORS allow surface origin; reject evil Origin on POST

## Test Commands

```bash
./dev_build.sh api db worker
./dev_start.sh
docker exec aiorg-api-1 pytest -q /app/code/tests
cd services/ui/code && npm run lint && npm run build
cd services/website/code && npm run build
```
