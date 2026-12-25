# syntax=docker/dockerfile:1
# Multi-stage build: stage 1 builds the Python packages, stage 2 is the small runtime image.

# ---------- Stage 1: builder ----------
FROM python:3.12-slim AS builder

WORKDIR /build
COPY requirements.txt .

# Build wheels for every dependency. The BuildKit cache mount keeps pip's download
# cache between builds, so rebuilds do not download the same packages again.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip wheel --wheel-dir /wheels -r requirements.txt


# ---------- Stage 2: runtime ----------
FROM python:3.12-slim

# Do not write .pyc files, send logs straight to stdout/stderr (visible in "docker logs").
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PORT=5000

# Install the pre-built wheels into a virtual environment: no compiler or pip cache
# is needed here, and only the finished packages end up in the image.
COPY --from=builder /wheels /wheels
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m venv /opt/venv \
    && pip install --no-index --find-links=/wheels -r requirements.txt \
    && rm -rf /wheels

# Run as an unprivileged user, never as root.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app
COPY notes/ ./notes/
COPY schema.sql ./

USER appuser
EXPOSE 5000

# Docker marks the container unhealthy if /health does not answer 200
# (/health checks that PostgreSQL and Redis are reachable).
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '5000') + '/health', timeout=4)"

# gunicorn is the production WSGI server; "exec" makes it PID 1 so it receives stop signals.
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${PORT} --workers 2 --access-logfile - --no-control-socket \"notes.app:create_app()\""]
