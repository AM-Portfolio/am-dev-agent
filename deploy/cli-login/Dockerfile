# Copy of deploy/cli-setup.Dockerfile; the original stays until the owner removes it (a test keeps them equal).
# Build: docker build -f deploy/cli-login/Dockerfile --build-arg BASE=<worker image> -t <tag> ../amctl
# Login pod image: the worker image plus amctl, so `am ai sync` fills the shared CLI home
# (skills, rules, agents, dev MCP hub) that every session Job mounts.
# Build context is the amctl repo:
#   docker build -f deploy/cli-setup.Dockerfile --build-arg BASE=<worker image> -t <tag> ../amctl
ARG BASE
FROM ${BASE}

RUN pip install --no-cache-dir "pyyaml>=6.0"

COPY src/ /opt/amctl/src/
COPY ai-catalog/ /opt/amctl/ai-catalog/
COPY catalog.yaml /opt/amctl/

ENV PYTHONPATH=/opt/amctl/src \
    AM_AI_CATALOG=/opt/amctl/ai-catalog \
    AM_MCP_ENVS=dev
