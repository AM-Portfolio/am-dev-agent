# Copy of Dockerfile.worker; the original stays until the owner removes it (a test keeps them equal).
# Build: docker build -f deploy/worker/Dockerfile -t <tag> .
# AM Dev Agent Worker — detached single-session coding worker
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    gnupg \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_22.x nodistro main" > /etc/apt/sources.list.d/nodesource.list \
    && apt-get update && apt-get install -y --no-install-recommends nodejs \
    && npm install -g @anthropic-ai/claude-code@2.1.354 @google/gemini-cli@0.74.1 @openai/codex@0.180.0 \
    && apt-get purge -y gnupg && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* /root/.npm

# Cursor CLI. Outside /home/node: the login volume is mounted over it.
ARG CURSOR_VERSION=2026.12.23-045d656
RUN url="https://downloads.cursor.com/lab/${CURSOR_VERSION}/linux/x64/agent-cli-package.tar.gz" \
    && curl -fsSL "$url" -o /tmp/cursor.tar.gz \
    && echo "$(curl -fsSL "$url.sha256" | cut -d' ' -f1)  /tmp/cursor.tar.gz" | sha256sum -c - \
    && mkdir -p /opt/cli/cursor && tar -xzf /tmp/cursor.tar.gz -C /opt/cli/cursor --strip-components=1 \
    && ln -s /opt/cli/cursor/cursor-agent /usr/local/bin/cursor-agent \
    && rm /tmp/cursor.tar.gz

# Antigravity CLI (agy), pinned by checksum.
ARG AGY_URL=https://storage.googleapis.com/antigravity-public/antigravity-cli/1.6.4-4620199824064512/linux-x64/cli_linux_x64.tar.gz
ARG AGY_SHA512=ec5844c3130cd78b9ccdb10ec9bf6f6ec960933b4cc3efe7c23c6a80b4635591d2a4b3cc9d8e25c5afe0b60adddca3452cbea67112bade42f09240ad5e1d3272
RUN curl -fsSL "$AGY_URL" -o /tmp/agy.tar.gz && echo "$AGY_SHA512  /tmp/agy.tar.gz" | sha512sum -c - \
    && tar -xzf /tmp/agy.tar.gz -C /tmp antigravity && install -m 0755 /tmp/antigravity /usr/local/bin/agy \
    && rm /tmp/agy.tar.gz /tmp/antigravity

# Session Jobs run as uid 1000; the mirror volume is root-owned, so git must be told to trust it.
RUN useradd --uid 1000 --create-home --home-dir /home/node node \
    && git config --system --add safe.directory '/mirror/*'

WORKDIR /app

COPY pyproject.toml README.md ./
COPY migrations/ migrations/
COPY src/ src/
RUN pip install --no-cache-dir ".[pg,redis,k8s,mcp]"

# Recorded in each trace. CI and local builds pass --build-arg DEV_AGENT_COMMIT=<sha>.
ARG DEV_AGENT_COMMIT=""
ENV DEV_AGENT_COMMIT=$DEV_AGENT_COMMIT

ENV TZ=Asia/Kolkata \
    DEV_AGENT_FILE_LOG=0

LABEL org.opencontainers.image.source="https://github.com/AM-Portfolio/am-dev-agent"

ENTRYPOINT ["python", "-m", "am_dev_agent.worker.run_session"]
