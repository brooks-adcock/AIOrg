# Project

## Layout

- `services/` is one directory per service, plus `docker-compose.dev.yml`. See `services/AGENTS.md`.
- `devops/` is one directory per environment. Variables live in that environment's `.env`. See `devops/AGENTS.md`.
- `docs/` holds the context needed to build the code. See `docs/AGENTS.md`.
- `scripts/` holds host-side dogfood helpers (fixtures, node toggles, test calls). See `scripts/AGENTS.md`.
- `.cursor/skills/` holds project skills. `initial-setup` brings a new project up. `prd` writes `docs/prd/prd.md`. `groom` writes the architecture and the build plan under `docs/architecture/`. `design` implements or changes UI against current UX practice and the repo's UI framework docs.

## Dev commands

Run these from the repo root. On macOS they use Docker Desktop; `./dev_start.sh` and `./dev_build.sh` start it when it is not running. `./dev_start.sh`, `./dev_stop.sh`, `./dev_build.sh`, and `./dev_bork.sh` use `~/Projects/Shared` when `dev_start_default.sh` or `dev_stop_default.sh` is there, and skip it when it is not.

- `./dev_build.sh` rebuilds every enabled service with no cache. `./dev_build.sh <service>` rebuilds one Compose service.
- `./dev_start.sh` starts the stack in the background. Logs append to `logs/docker.log`.
- `./dev_stop.sh` stops the stack.
- `./dev_tail.sh` follows `logs/docker.log`.
- `./dev_bork.sh` removes the stack, its volumes, and unused Docker data. It does not use real secrets.
