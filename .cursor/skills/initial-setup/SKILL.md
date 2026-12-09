---
name: initial-setup
description: Set up a new project from this template. Detect the machine, install prerequisites, keep secrets as 1Password or Dashlane references, choose the stack with the user, scaffold services to hello world, and verify with dev_build.sh. Use when the user asks for initial setup, a new project, scaffolding, or machine prerequisites.
---

# Initial setup

Do these steps in order. Ask when a step says to ask. Do not change `services/` before the project discussion.

## 1. Machine

Detect the OS.

- macOS: `uname` is Darwin.
- Linux: `uname` is Linux.
- Windows: `OS` is Windows_NT, or the shell is PowerShell.

## 2. Package manager

Confirm one package manager works before installing anything else.

- macOS: MacPorts (`port`) is the default. If it is missing, ask the user if they want Macports or Homebrew, leaning toward MacPorts. 
- Linux: use the manager already installed (`apt`, `dnf`, `pacman`, `zypper`, or `apk`). Do not add a second one.
- Windows: use whichever of `winget`, `choco`, or `scoop` is already installed. If none are installed, ask which to use.

## 3. Prerequisites

Install only what is missing.

- macOS: Xcode command line tools. `xcode-select -p` must succeed. If it does not, run `xcode-select --install` and wait for that to finish before MacPorts.
- Every OS: `git`.
- Every OS: Docker. On macOS and Windows that is Docker Desktop. On Linux, install Docker from the distro packages. `docker info` must succeed before a build.

Use `docker compose` (the plugin), not the `docker-compose` binary.

On macOS, `dev_start.sh` and `dev_build.sh` use Docker Desktop and start it when it is not running. `dev_stop.sh` and `dev_bork.sh` use that same Docker Desktop context.

## 4. Secrets

Do not write secret values to disk.

Detect a password manager:

- 1Password: `op` on `PATH`, or the 1Password app installed.
- Dashlane: `dcli` on `PATH`, or the Dashlane app installed.

If both are present, ask which to use. If neither is detected, ask the user directly. Only if they decline a password manager may secret values go in an untracked env file.

References are safe to commit in `devops/<environment>/.env`:

- 1Password: `op://<vault>/<item>/<field>`, resolved with `op run` or `op inject`.
- Dashlane: `dl://<secret_identifier>/<field>`, resolved with `dcli exec` or `dcli inject`.

`devops/local/.env` is local. `devops/prod/.env` is production. Do not create a root `.env`. Replace any plaintext secret already in those files with a reference.

## 5. Project discussion

Ask before changing services. Suggest these defaults:

- Simple app: Next.js only, in `services/ui`. No separate API.
- Complex AI work: Next.js UI plus a Python API in `services/api`. FastAPI is the preferred Python framework.
- Database: Postgres in `services/db`, unless they want Supabase or another database.
- Mobile: `services/ui_mobile` only if they want a Capacitor build.

## 6. Scaffold and verify

After they choose, rearrange `./services` so each chosen service builds and serves a hello world. Follow `services/AGENTS.md`: `Dockerfile.dev`, optional `start.sh`, application code in `code/`.

- Enable chosen services in `services/docker-compose.dev.yml` by removing `profiles: ["disabled"]`. Leave unchosen services disabled.
- Next.js responds on port 3000.
- A Python API, when chosen, responds on port 8888.
- Postgres, when chosen, stays in `services/db`. Database passwords in the env templates are secret references, not plaintext.
- Supabase, when chosen, runs on Docker and does not use the `services/db` Postgres image for that database.
- Update each service's `AGENTS.md` file so it describes the stack just chosen.
- Run `./dev_build.sh` from the repo root. Fix the scaffold until that build succeeds.
- Point the user at the root `AGENTS.md` for the layout and the `./dev_*` commands.
