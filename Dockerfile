# syntax=docker/dockerfile:1.4
# =============================================================================
# Amber Computer — Production Multi-Stage Dockerfile
# Track 01: Amber General Intelligence (AGI) — "The Devin for Construction"
# Hardened, Unprivileged Non-Root Execution (UID 10001: amber)
# =============================================================================

# Stage 1: Dependency Builder
FROM python:3.11-slim-bookworm AS builder

WORKDIR /build

# Install build essentials
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install uv for deterministic dependency resolution
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

# Copy dependency manifests
COPY pyproject.toml requirements.txt ./

# Build isolated virtual environment
RUN uv venv /opt/venv && \
    . /opt/venv/bin/activate && \
    uv pip install --no-cache -r requirements.txt

# -----------------------------------------------------------------------------
# Stage 2: Minimal Production Runtime
# -----------------------------------------------------------------------------
FROM python:3.11-slim-bookworm AS runner

LABEL maintainer="Zyrodev Engineering Team <engineering@ambercomputer.io>"
LABEL description="Amber Computer - Construction Intelligence Workstation (Devin for Construction)"

WORKDIR /app

# Install runtime dependencies: curl for healthcheck, sqlite3 for DB diagnostics
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    sqlite3 \
    && rm -rf /var/lib/apt/lists/*

# Create unprivileged system user and group (Least Privilege Principle: UID 10001, GID 10001)
RUN groupadd -g 10001 amber && \
    useradd -u 10001 -g amber -d /app -s /usr/sbin/nologin amber

# Copy virtual environment from builder stage
COPY --from=builder --chown=amber:amber /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Create persistent storage directories with strict unprivileged ownership
RUN mkdir -p /app/data /app/data/backups /app/logs /app/artifacts && \
    chown -R amber:amber /app/data /app/logs /app/artifacts

# Copy application source code and operations scripts
COPY --chown=amber:amber amber/ /app/amber/
COPY --chown=amber:amber scripts/ /app/scripts/
COPY --chown=amber:amber main.py pyproject.toml /app/

# Declare volume mount for SQLite WAL persistence and backups
VOLUME ["/app/data"]

# Environment defaults
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    AMBER_ENV=production \
    AMBER_HOST=0.0.0.0 \
    AMBER_PORT=8000 \
    AMBER_DB_PATH=/app/data/amber_state.db

# Drop root privileges permanently to unprivileged user
USER amber:amber

EXPOSE 8000

# Health check probe against API health endpoint
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

ENTRYPOINT ["python", "main.py"]
CMD ["--port", "8000"]
