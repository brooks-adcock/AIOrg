# Infrastructure Architecture (Local & AWS)

Local Docker Compose and AWS serverless infrastructure layout for AIOrg. Designed for modular deployment (no monolith), exact S3/Postgres parity between local and AWS, and near-$0 idle cost during POC.

---

## 1. Local ↔ AWS Component Map

| Layer | Local (`services/docker-compose.dev.yml`) | AWS (`devops/prod/cdk/`) |
|---|---|---|
| **Web UI (Graph Editor)** | `services/ui` — React/Vite dev server (`:3000`) | Static build in **Amazon S3** behind **Amazon CloudFront** (OAC, SPA fallback) |
| **API / Control Plane** | `services/api` — Python 3.12 (`:8888`) | **API Gateway (HTTP API)** → **AWS Lambda** (Python 3.12) |
| **Worker & Python Connectors** | `services/worker` — Python 3.12 polling loop sharing handler code | **Amazon SQS** (+ DLQ) & **EventBridge** → **AWS Lambda** (Python 3.12, ≤ 15 min) |
| **Database** | `services/db` — `pgvector/pgvector:pg17` (`:5432`) | **Aurora PostgreSQL 17 Serverless v2** (`MinCapacity = 0` ACUs, auto-pause, `pgvector`, Data API enabled) |
| **Blob Storage** | `services/minio` — MinIO S3-compatible container (`:9000` API, `:9001` console) | **Amazon S3** private bucket (`<tenant_id>/blobs/<sha256>.zst`, SSE-S3) |
| **Secrets & Connector Creds** | `devops/local/.env` (`dl://` resolved in memory via `devops/resolve_secrets.sh`) | **AWS Secrets Manager** (platform keys + per-tenant `connector_connections.secret_ref` ARNs) |
| **IaC & Deployment** | `./dev_build.sh`, `./dev_start.sh`, `./dev_stop.sh` | **AWS CDK (Python)** in `devops/prod/cdk/`, invoked via `devops/prod/deploy.sh` |

---

## 2. Environment Parity Strategy

1. **Identical Blob API (`boto3` S3):** Both local (`S3_ENDPOINT_URL=http://minio:9000`) and AWS (default AWS endpoint) use `boto3` S3 calls against the configured `S3_BUCKET`. No separate local-disk adapter needed.
2. **Identical Postgres 17 + `pgvector` Schema:** Local `services/db` uses `pgvector/pgvector:pg17` matching Aurora PG 17 (`docs/architecture/data_architecture.md`).
3. **Shared Python Execution Core:** The DAG runner, LLM executor, and Python connector handlers live in shared Python modules invoked by:
   - a lightweight Postgres polling loop (`SKIP LOCKED`) in `services/worker` locally, and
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

## 5. Planned Local `services/` Changes (Next Step)

When wiring local Compose under `services/`:
- Update `services/db/Dockerfile.dev` from `postgres:17-alpine` to `pgvector/pgvector:pg17`.
- Add `services/minio/` (or MinIO + bucket-init service in `services/docker-compose.dev.yml`) exposing `:9000` and `:9001` and auto-creating `S3_BUCKET`.
- Add `services/worker/` for the local Python DAG/connector runner loop.
- Enable `db`, `api`, `worker`, `minio`, and `ui` in `services/docker-compose.dev.yml`.
