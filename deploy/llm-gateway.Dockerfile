# LLM gateway image: the CLI worker image (cursor-agent, agy, claude, codex already installed) plus this package.
# Build context: this repo's root.
#   docker build -f deploy/llm-gateway.Dockerfile \
#     --build-arg BASE=ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-cli:local-amctl-rules \
#     -t ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-llm-gateway:<tag> .
# Push with docker's own login, then apply deploy/dev-llm-gateway.yaml. See docs/cli-llm-gateway/DEPLOY.md.
# Default so a build that cannot pass --build-arg (CI) still works; override for another base.
ARG BASE=ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-cli:local-amctl-rules
FROM ${BASE}

USER root
COPY pyproject.toml README.md /opt/am-dev-agent/
COPY src/ /opt/am-dev-agent/src/
RUN pip install --no-cache-dir /opt/am-dev-agent
USER 1000

# The CLI base image runs the worker entrypoint; reset it so CMD below is what starts.
ENTRYPOINT []
ENV DEV_AGENT_HOST=0.0.0.0 \
    DEV_AGENT_PORT=8095
EXPOSE 8095
CMD ["uvicorn", "am_dev_agent.features.llm_gateway.standalone:app", "--host", "0.0.0.0", "--port", "8095"]
