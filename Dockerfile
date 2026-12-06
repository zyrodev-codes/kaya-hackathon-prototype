# syntax=docker/dockerfile:1.4
# Amber Computer: workstation, REST API and MCP server in one image.
# Build:  docker compose up --build        Open: http://localhost:8000
# Runs as an unprivileged user (UID 10001). Project data is baked in read-only; the job database lives in the /app/data/state volume.

# Stage 1: install the pinned dependencies into a virtual environment
FROM python:3.11-slim-bookworm AS builder

WORKDIR /build
COPY --from=ghcr.io/astral-sh/uv:0.8.3 /uv /bin/uv
COPY requirements.txt ./
RUN uv venv /opt/venv && \
    . /opt/venv/bin/activate && \
    uv pip install --no-cache -r requirements.txt

# Stage 2: runtime
FROM python:3.11-slim-bookworm AS runner

LABEL description="Amber Computer: AI agent for construction buyout and schedule decisions, with human approval and cited sources"

WORKDIR /app

RUN groupadd -g 10001 amber && \
    useradd -u 10001 -g amber -d /app -s /usr/sbin/nologin amber

COPY --from=builder --chown=amber:amber /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Code, example projects and the demo prompts (read-only at run time)
COPY --chown=amber:amber amber/ /app/amber/
COPY --chown=amber:amber data/projects/ /app/data/projects/
COPY --chown=amber:amber scripts/ /app/scripts/
COPY --chown=amber:amber eval/scenarios.yaml /app/eval/scenarios.yaml
COPY --chown=amber:amber main.py pyproject.toml /app/

# The only place the app writes: the job database, its approval secret and the model-response cache.
# Note: no VOLUME instruction here because cloud builders like Railway disallow it; docker-compose.yml and Railway mount /app/data/state externally.
RUN mkdir -p /app/data/state /app/data/state/llm_cache && chown -R amber:amber /app/data

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    AMBER_ENV=production \
    AMBER_HOST=0.0.0.0 \
    AMBER_PORT=8000 \
    AMBER_DB_PATH=/app/data/state/amber_state.db \
    AMBER_LLM_CACHE_DIR=/app/data/state/llm_cache

USER amber:amber
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os,urllib.request,sys; p=os.getenv('PORT') or os.getenv('AMBER_PORT') or '8000'; sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{p}/health', timeout=4).status == 200 else 1)"

ENTRYPOINT ["python", "main.py"]
CMD []
