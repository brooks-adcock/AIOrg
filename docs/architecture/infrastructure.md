# Infrastructure Architecture (Local & AWS)

Local Docker Compose and AWS serverless infrastructure layout for AIOrg. Designed for modular deployment (no monolith), exact S3/Postgres parity between local and AWS, and near-$0 idle cost during POC.

---

## 1. Local ↔ AWS Component Map

| Layer | Local (`services/docker-compose.dev.yml`) | AWS (`devops/prod/cdk/`) |
|---|---|---|
| **Web UI (Graph Editor)** | `services/ui` — React/Vite dev server (`:3000`) | Static build in **Amazon S3** behind **Amazon CloudFront** (OAC, SPA fallback) |
| **API / Control Plane** | `services/api` — Python 3.12 (`:8888`) | **API Gateway (HTTP API)** → **AWS Lambda** (Python 3.12) |
| **Worker & Python Connectors** | `services/worker` — Python 3.12 concurrent `ThreadPoolExecutor` polling loop (`WORKER_MAX_CONCURRENCY=5`) sharing `aiorg/executor.py` & `aiorg/llm.py` | **Amazon SQS** (+ DLQ) & **EventBridge** → **AWS Lambda** (Python 3.12, ≤ 15 min) |
| **Database** | `services/db` — `pgvector/pgvector:pg17` (`:5432`) | **Aurora PostgreSQL 17 Serverless v2** (`MinCapacity = 0` ACUs, auto-pause, `pgvector`, Data API enabled) |
| **Blob Storage** | `services/minio` — MinIO S3-compatible container (`:9000` API, `:9001` console) | **Amazon S3** private bucket (`<tenant_id>/blobs/<sha256>.zst`, SSE-S3) |
| **Secrets & Connector Creds** | `SECRET_BACKEND=local_vault` (`secret_vault_entries` in Postgres) + `devops/local/.env` (`dl://` resolved in memory) | `SECRET_BACKEND=aws_secrets_manager` (**AWS Secrets Manager** `arn:aws:secretsmanager:...` via `SecretVault` adapter) |
| **Identity & SSO** | `AUTH_MODE=dev_bypass` (`X-Dev-User-Id`, `X-Dev-Group-Slug` via `IdentityProvider` adapter) | `AUTH_MODE=auth0` (Auth0 Organizations JWKS + `org_id` via `IdentityProvider` adapter) |
| **LLM Execution, Co-Edit & Tracing** | `LLM_BACKEND=direct` (`DirectApiRouterProvider` → Anthropic + Gemini via Dashlane `dl://` keys; `local_deterministic` for offline unit tests) | `LLM_BACKEND=bedrock` (**Amazon Bedrock** `Converse` API + **Langfuse** tracing via `BedrockConverseProvider`) |
| **IaC & Deployment** | `./dev_build.sh`, `./dev_start.sh`, `./dev_stop.sh` | **AWS CDK (Python)** in `devops/prod/cdk/`, invoked via `devops/prod/deploy.sh` |

---

## 2. Environment Parity & Adapter Strategy

1. **Identical Blob API (`boto3` S3 in `aiorg/blobs.py`):** Both local (`S3_ENDPOINT_URL=http://minio:9000`) and AWS (default AWS endpoint) use `boto3` S3 calls against the configured `S3_BUCKET`. No separate local-disk adapter needed.
2. **Identical Postgres 17 + `pgvector` Schema (`aiorg/db.py`):** Local `services/db` uses `pgvector/pgvector:pg17` matching Aurora PG 17 (`docs/architecture/data_architecture.md`), enforcing `app_user` RLS via `set_config('app.current_tenant_id', ..., true)`.
3. **Typed `Protocol` Adapters with `APP_ENV=prod` Fail-Closed Guard:** Route handlers (`handlers/*`) and domain services (`aiorg/nodes.py`, `aiorg/commit.py`) never branch on `APP_ENV` or call cloud SDKs directly. Instead, three factory-resolved `Protocol` adapters encapsulate local vs. production infrastructure:
   - **`IdentityProvider` (`aiorg/auth.py`, `AUTH_MODE=dev_bypass | auth0`):** Resolves `AuthContext` (`tenant_id`, `user_id`, `group_ids`, `is_admin`, `can_manage_secrets`, `mode`) from `X-Dev-User-Id` / `X-Dev-Group-Slug` locally or verified Auth0 JWT claims (`org_id`, `sub`) in production.
   - **`SecretVault` (`aiorg/secrets.py`, `SECRET_BACKEND=local_vault | aws_secrets_manager`):** Stores, rotates, and deletes write-only connector credentials behind an opaque `secret_ref` (`vault:<uuid>` backed by `secret_vault_entries` locally; `arn:aws:secretsmanager:...` backed by `boto3.client("secretsmanager")` in production) while computing `masked_hint` at write time.
   - **`LlmProvider` / `LlmRuntime` (`aiorg/llm.py`, `LLM_BACKEND=direct | local_deterministic | bedrock`):** Runs agent DAG execution (`aiorg/executor.py`) and prompt co-editing via `DirectApiRouterProvider` (`AnthropicProvider` + `GeminiProvider` over `httpx` in local dev), `LocalDeterministicProvider` (fast offline unit tests), or `BedrockConverseProvider` (`boto3.client("bedrock-runtime").converse(...)` with optional Langfuse trace emission in production).
   - **Fail-Closed Production Invariant:** When `APP_ENV=prod`, adapter factories reject `AUTH_MODE=dev_bypass`, `SECRET_BACKEND=local_vault`, and any `LLM_BACKEND` other than `bedrock` at startup/resolution time with `RuntimeError`.
4. **Shared Python Execution Core:** The DAG runner (`aiorg/executor.py`), LLM providers (`aiorg/llm.py`), and Python connector handlers live in shared Python modules under `services/api/code/aiorg/` invoked by:
   - a concurrent Postgres polling loop (`ThreadPoolExecutor` with `WORKER_MAX_CONCURRENCY`, default `5`, claiming via `claim_ready_agent_runs` / `SKIP LOCKED`) in `services/worker` locally, and
   - SQS/EventBridge-triggered AWS Lambda handlers in production.

---

## 3. AWS Serverless & POC Cost Hygiene

- **Scale-to-zero compute everywhere:** S3 + CloudFront, API Gateway + Lambda, SQS + Lambda, and Aurora Serverless v2 (`MinCapacity = 0` ACUs, 5-minute idle auto-pause) drop compute costs to **$0 when idle**.
- **No NAT Gateway during POC:** By enabling the **RDS Data API** on Aurora Serverless v2, Lambdas run *outside* a VPC and reach both Aurora (via HTTPS Data API) and external LLM / SaaS APIs directly without paying ~$32/month for a NAT Gateway or ~$11+/month for RDS Proxy.
  - *Note on future scaling:* If high-throughput direct TCP connections to Postgres are needed later, Lambdas can move into the VPC with RDS Proxy / VPC Endpoints without changing any SQL or application logic.
- **No OpenSearch Serverless:** Leaf hybrid search stays inside Postgres (`pgvector` HNSW + stored `tsvector` GIN).
- **Primary variable cost:** LLM API tokens, controlled via debounce windows, `skipped_noop` short-circuiting, `tenants.max_concurrent_runs`, and `tenants.monthly_token_budget`.

---

## 4. `devops/` Layout

```
devops/
├── AGENTS.md
├── compose_project_name.sh
├── ensure_docker.sh
├── resolve_secrets.sh
├── local/
│   └── .env                  # Non-secret local config + dl:// references
└── prod/
    ├── .env                  # Prod config + dl:// references (no secret values)
    ├── deploy.sh             # Single-command deploy wrapper (resolves env, builds UI, runs CDK)
    └── cdk/
        ├── cdk.json
        ├── requirements.txt
        ├── app.py
        └── stacks/
            ├── __init__.py
            └── aiorg_stack.py
```

---

## 5. Local `services/` & Host `scripts/` Layout

Local Compose (`services/docker-compose.dev.yml`) runs:
- `db` (`pgvector/pgvector:pg17`, port `:5432`) with migrations `001`–`009` applied automatically on container initialization.
- `minio` (S3-compatible blob store on `:9000` / console `:9001`) plus automatic `S3_BUCKET` initialization.
- `api` (FastAPI on `:8888`, mounting `services/api/code`).
- `worker` (Python 3.12 concurrent `SKIP LOCKED` runner mounting `services/worker/code` and sharing `services/api/code/aiorg/`).
- `ui` (React 19 + Vite 8 SPA on `:3000`).

Host-side dogfood helpers live in `scripts/` (see `scripts/AGENTS.md`): `turn_on_some.py`, `clear_dogfood.py`, `send_test_call.py`, and Markdown call fixtures under `scripts/fixtures/calls/`.
