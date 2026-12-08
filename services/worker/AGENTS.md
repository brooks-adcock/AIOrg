# Worker

Local Python DAG / connector runner. In AWS this same handler code is invoked by SQS and EventBridge → Lambda.

Shares execution core with `services/api`. Locally it polls Postgres (`SKIP LOCKED`) on `WORKER_POLL_INTERVAL_SECONDS`.
