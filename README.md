# sk-39-app - Notes

Source code and container image of the **Notes** app, the same Flask app as in
Homework 1 (Vagrant): users can register, log in and keep private notes.
PostgreSQL stores the users and notes, Redis caches each user's note list and
counts failed logins.

The GitHub Actions workflow in this repository builds the Docker image with
BuildX and publishes it to the GitHub Container Registry:

`ghcr.io/devops-fri-26/sk-39-app`

The deployment (Docker Compose, nginx, HTTPS) lives in the `sk-39-containerization` repository.

## Files

| File | Purpose |
| --- | --- |
| `notes/` | Flask application (`notes/app.py`, templates, CSS) |
| `schema.sql` | Tables `users` and `notes` (created by the app at start) |
| `requirements.txt` | Pinned Python dependencies |
| `Dockerfile` | Multi-stage build of the app image |
| `.dockerignore` | Files left out of the build context |
| `.github/workflows/build.yml` | BuildX build and publish to GHCR |
| `tests/` | Tests from Homework 1 (not part of the image) |

## Configuration

All settings come from environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `SECRET_KEY` | *(required)* | Secret that signs the session cookie |
| `DATABASE_URL` | `postgresql://notes@db:5432/notes` | PostgreSQL connection |
| `REDIS_URL` | `redis://redis:6379/0` | Redis connection |
| `PORT` | `5000` | Port gunicorn listens on |
| `SESSION_COOKIE_SECURE` | `true` | Send the session cookie only over HTTPS (set `false` only for local tests over plain HTTP) |
| `INIT_DB` | `true` | Create the tables from `schema.sql` at start |

Endpoints: `/` (notes), `/login`, `/register`, `/health` (also `/healthz`: checks PostgreSQL and Redis, 200 = ok, 503 = problem), `/metrics` (Prometheus).

## Dockerfile

The `Dockerfile` has two stages:

1. **builder** (`python:3.12-slim`): builds wheels of all dependencies from `requirements.txt`.
2. **runtime** (`python:3.12-slim`): installs those wheels into a virtual environment `/opt/venv`, copies only the app and `schema.sql`, and runs as the unprivileged user `appuser`.

Optimizations:

- **Multi-stage build**: build tools and pip's download cache stay in the builder stage and are not part of the final image.
- **BuildKit cache mounts** (`--mount=type=cache,target=/root/.cache/pip`): pip reuses downloaded packages between builds.
- **Pre-built wheels**: `psycopg2-binary` ships its own PostgreSQL client library, so the runtime image needs no compiler and no extra system packages.
- **Non-root user**: the app runs as `appuser` (uid 10001).
- **Small build context**: `.dockerignore` excludes `.git`, tests, docs and `.env` files.
- **Health check**: `HEALTHCHECK` calls `/health`, so Docker knows whether the app and its dependencies work.
- **gunicorn** as PID 1 (`exec`), 2 workers, logs to stdout.

## Build locally

```bash
docker buildx build --load -t sk-39-app:local .

# run it (needs a PostgreSQL and a Redis reachable as db / redis, e.g. on a shared Docker network)
docker run --rm -p 5000:5000 \
  -e SECRET_KEY="$(openssl rand -hex 32)" \
  -e DATABASE_URL="postgresql://notes:password@db:5432/notes" \
  -e REDIS_URL="redis://redis:6379/0" \
  sk-39-app:local

curl http://localhost:5000/health
docker images sk-39-app:local     # image size
```

Without Docker, the app can run directly:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
SECRET_KEY=dev DATABASE_URL=... REDIS_URL=... gunicorn --bind 127.0.0.1:5000 "notes.app:create_app()"
```

## CI/CD (GitHub Actions)

`.github/workflows/build.yml` runs on every push to `main`, on version tags (`v*`), on pull requests to `main`, and manually (`workflow_dispatch`).

1. `actions/checkout` gets the code.
2. `docker/setup-buildx-action` enables BuildX (BuildKit).
3. `docker/login-action` logs in to `ghcr.io` with the automatic `GITHUB_TOKEN` (skipped for pull requests).
4. `docker/metadata-action` creates the tags: `latest` on `main`, `sha-<commit>`, the version for tags like `v1.0.0`, and `pr-<number>` for pull requests. It also adds OCI labels.
5. `docker/build-push-action` builds the image and pushes it to GHCR, except for pull requests, which only build. Layers are cached in the GitHub Actions cache (`cache-from/cache-to: type=gha`).

The workflow only needs `contents: read` and `packages: write`.
