# Services

One directory per service. Everything required to build and run that service lives in its own directory.

- The Dockerfile defines the image. This template uses `Dockerfile.dev`.
- Other files beside it are supporting artifacts for that service only: start scripts, dependency lists, and config the container mounts. Add only what that service needs.
- Deployed application source goes in a `code/` subdirectory. A service with no application of its own, such as a database image, can omit `code/`.

```
services/<service>/
  Dockerfile.dev
  start.sh            # optional supporting artifact
  requirements.txt    # optional supporting artifact
  code/               # application the container deploys
```

`docker-compose.dev.yml` lives in this directory. Build contexts and volume paths in it are relative to `services/`, not the repo root.

Add a service by creating `services/<name>/` in this shape. Keep service Dockerfiles and source out of the repo root.
