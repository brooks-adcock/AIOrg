# Implementation Notes — `26_12_15_agents_work`

## Completed & Verified (2026-12-15)

- Implemented polymorphic `LlmProvider` (`list_models()`, `invoke()`) in `services/api/code/aiorg/llm.py` (`AnthropicProvider`, `GeminiProvider`, `DirectApiRouterProvider`, `BedrockConverseProvider`, `LocalDeterministicProvider`), decoupled from `aiorg.auth` / FastAPI so `services/worker` imports it cleanly.
- Wired Dashlane `dl://` references in `devops/local/.env` (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `LLM_BACKEND=direct`) and `services/docker-compose.dev.yml` (`api` + `worker`); added `httpx==0.28.1` to `services/worker/requirements.txt`.
- Built `services/api/code/aiorg/executor.py` and wired `services/worker/code/main.py` to execute LLM runs across `document`, `append_only` collection, `keyed` collection, and CRM specialist (`crm/accounts`, `crm/opportunities`) outputs with `usage_events` and `version_sources`.
- Enabled reactive starter `llm` agents (`is_enabled=true`, `trigger_mode='reactive'`, `debounce_seconds=2`, `triggers_run=true`) in `seed.py`, excluded `python_connector` MCP hubs from `recompute_agent_dependencies()`, added `{"reset": true}` to `POST /v1/seed/dogfood`, and added `POST /v1/agents/{agent_id}/run` + **Run now** button in `node-drawer.tsx`.
- Rebuilt `worker` (`./dev_build.sh worker`) and restarted stack (`./dev_start.sh`); 62/62 backend `pytest` tests and UI `npm run lint` + `npm run build` pass.

## Next Session Hand-off: Synthetic Zoom Customer Conversation Percolation

Goal: Test the live `LLM_BACKEND=direct` pipeline end-to-end to surface real gremlins:

1. Reset dogfood DB to initial state via `POST http://localhost:8888/v1/seed/dogfood` with `{"reset": true}` (`X-Tenant-Slug: dogfood`).
2. Look up `Account & Prospect Conversations` (`raw/prospect-calls`) context ID via `GET /v1/graph`.
3. Write a script that posts a realistic, confabulated customer call transcript (as if arriving from Zoom) to `POST /v1/contexts/{conversations_id}/children` packed with concrete nuggets for every downstream department:
   - **Sales / CRM:** Named seeded account(s) (Pindrop / ServiceTrade), deal stage progress, champion concerns, next steps, renewal risk/expansion signals, and closed-won/handoff cues.
   - **Product / Engineering:** Unmet feature gaps (e.g., SCIM >500 users, RBAC audit exports), specific bugs/defects, architecture/security needs so `Product Researcher -> Product Manager -> Engineering Planning` and `Bug Triage` produce rich PRDs, bugs, and stories.
   - **CX:** Customer onboarding/support pain points for `CX Evangelist`.
   - **Marketing / Enablement:** Explicit pricing/packaging objections and named competitor comparisons so `Objection Analyst -> Battlecard Writer -> SDR Enablement / AE Enablement` all generate grounded updates.
4. Observe live wave percolation in `aiorg-worker-1` logs (`docker logs -f aiorg-worker-1`), DB (`agent_runs`, `context_versions`, `usage_events`), and UI (`http://localhost:3000`), and fix any gremlins uncovered.
5. Note: Changes on branch `26_12_15_agents_work` are currently uncommitted.
