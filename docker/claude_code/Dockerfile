# Image for `claude_code` builds: the base build image plus one pinned Claude Code CLI.
#
# Build the base first:   docker build -t hippo-bench/python:3.12-v1 docker/python
# Then this one:          docker build -t hippo-bench/claude-code:2.1.269-v1 docker/claude_code
#
# Zero harness: nothing is added but the CLI and the runtime it needs. No CLAUDE.md, no
# AGENTS.md, no settings, no MCP config, no skills, and no API key (the key stays with
# the host-side proxy). Containers from this image join only an internal Docker network
# whose single peer is the keyless relay to that proxy (src/hippo/sandbox/docker.py).
ARG BASE_IMAGE=hippo-bench/python:3.12-v1
FROM ${BASE_IMAGE}

# Keep this equal to CLAUDE_CODE_VERSION in src/hippo/builders/claude_code.py: the flags
# and environment variables the builder uses were checked against this version.
ARG CLAUDE_CODE_VERSION=2.1.269

# Node is here only to install and run the CLI. The npm cache and any CLI state written
# during installation are removed, so the image holds no package cache and no config.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git nodejs npm ripgrep \
    && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force \
    && rm -rf /var/lib/apt/lists/* /root/.npm /root/.claude /root/.claude.json \
    && claude --version | grep -F "${CLAUDE_CODE_VERSION}"

WORKDIR /workspace
