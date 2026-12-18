# AM Dev Agent — build context: repo root (am-pipelines: working_directory ".", build_context ".")
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# git: per-session worktrees; curl: container healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY migrations/ migrations/
COPY src/ src/
RUN pip install --no-cache-dir ".[pg,redis,k8s,temporal,mcp]"

ENV TZ=Asia/Kolkata \
    DEV_AGENT_HOST=0.0.0.0 \
    DEV_AGENT_PORT=8095

EXPOSE 8095

HEALTHCHECK --interval=30s --timeout=3s --start-period=30s --retries=3 \
  CMD curl -f http://localhost:8095/api/v1/dev-agent/health || exit 1

CMD ["uvicorn", "am_dev_agent.app:app", "--host", "0.0.0.0", "--port", "8095"]
