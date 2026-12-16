# API

Python FastAPI control plane on port 8888. Application source lives in `code/`.

- **Local:** `uvicorn` via `start.sh` (`python main.py`).
- **AWS:** same ASGI app behind API Gateway → Lambda (adapter such as Mangum when wired in CDK).
- **Stack:** FastAPI + Pydantic, `psycopg`, `boto3` (MinIO/S3, AWS Bedrock Converse, AWS Secrets Manager), `httpx` for outbound providers (Anthropic, Gemini, Tavus).
- Shared domain code lives in `code/aiorg/` (also mounted into `services/worker`).

Verify with `curl http://localhost:8888/healthz` after `./dev_start.sh`.
