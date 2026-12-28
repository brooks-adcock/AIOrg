# Worker

Local Python DAG / connector runner. In AWS this same handler code is invoked by SQS and EventBridge → Lambda.

Shares execution core (`aiorg/executor.py`, `aiorg/llm.py`) with `services/api`. Locally it polls Postgres (`claim_ready_agent_runs` / `SKIP LOCKED`) on `WORKER_POLL_INTERVAL_SECONDS` (default `2`) and executes runs concurrently in a `ThreadPoolExecutor` bounded by `WORKER_MAX_CONCURRENCY` (default `5`).
