# Devops

Each subdirectory is one environment. The environment variables for that environment live in its `.env`.

- `resolve_secrets.sh` reads an environment's `.env`, resolves Dashlane `dl://` values in memory via `dcli exec`, and prints shell exports for the caller to `eval`. It does not write secret files. `dev_start.sh`, `dev_build.sh`, and `dev_stop.sh` call it with `local` before Docker Compose. `dev_bork.sh` and `dev_tail.sh` do not call it.
- `compose_project_name.sh` names the Compose project from the git remote, so checkouts do not share the `services` project name.
- `ensure_docker.sh` is sourced by the dev scripts. On macOS it points Docker at Docker Desktop. `dev_start.sh` and `dev_build.sh` start Docker Desktop when it is not running.
- `local/` is local development.
- `prod/` is production. It will hold whatever artifacts a production deploy needs, so an agent can deploy with the single command `deploy`.
