# QwenPaw Creator Docker image — built on top of the official QwenPaw image.
#
# This dramatically reduces build time by reusing the official image which
# already contains:
#   - Python toolchain (python3, pip, venv, build-essential)
#   - System tools (curl, git, supervisor, vim, gettext-base)
#   - Desktop environment (xfce4, xvfb, dbus-x11)
#   - CJK fonts (fonts-wqy-zenhei, fonts-wqy-microhei)
#   - Chromium and all Playwright runtime dependencies
#   - QwenPaw host application and console frontend
#
# Build stages:
#   Stage 1: creator-ui-builder — builds Creator UI SPA
#   Final stage: runtime — adds Creator plugin on top of official QwenPaw image

# Image ARGs must be declared before the first FROM; RUN arguments are
# redeclared in the stage that consumes them.
# The base image uses ACR for users in China. Node uses the pinned official
# image by default; override NODE_IMAGE to use an ACR Node mirror.
ARG QWENPAW_BASE_IMAGE=agentscope-registry.ap-southeast-1.cr.aliyuncs.com/agentscope/qwenpaw:latest
ARG NODE_IMAGE=node:22.23.4-slim

# PyPI mirror for faster package downloads in China.
# Override with --build-arg PYPI_INDEX_URL=https://pypi.org/simple/ for global mirror.
ARG PYPI_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/

# -----------------------------------------------------------------------------
# Stage 1: build Creator UI frontend.
# -----------------------------------------------------------------------------
FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS creator-ui-builder
WORKDIR /app
# The UI build ends with scripts/verify-package.mjs, which resolves the plugin
# root as <ui>/scripts/../.. and asserts every plugin.json pack_requires entry
# (backend/skills/**, player/ivb/static/**). Building a bare ui/ copy therefore
# fails on a missing <root>/plugin.json; stage the whole plugin instead.
COPY plugins/apps/qwenpaw-creator /app/plugin
# The Creator UI imports the shared player runtime via ../../../../player/... ,
# which resolves outside ui/. Stage 1 needs it at /app/player or rollup cannot
# resolve the import.
COPY plugins/apps/qwenpaw-creator/player /app/player
RUN cd /app/plugin/ui && npm ci --include=dev && npm run build

# Keep the pinned Node distribution available for the runtime stage.
FROM ${NODE_IMAGE} AS node-runtime

# -----------------------------------------------------------------------------
# Final stage: runtime image with Creator plugin on top of official QwenPaw.
# -----------------------------------------------------------------------------
FROM ${QWENPAW_BASE_IMAGE}

ARG PYPI_INDEX_URL

# The QwenPaw base image may not be rebuilt with the repository Node pin yet.
# Overlay Node-owned files so the final runtime always matches .nvmrc.
COPY --from=node-runtime \
  /usr/local/bin/node \
  /usr/local/bin/npm \
  /usr/local/bin/npx \
  /usr/local/bin/
COPY --from=node-runtime \
  /usr/local/lib/node_modules/npm \
  /usr/local/lib/node_modules/npm
# Newer Node images ship without corepack; overlay it only when the
# pinned node-runtime stage still carries it.
RUN --mount=type=bind,from=node-runtime,source=/usr/local,target=/nodeusr \
    (cp /nodeusr/bin/corepack /usr/local/bin/ 2>/dev/null || true) && \
    (cp -r /nodeusr/lib/node_modules/corepack /usr/local/lib/node_modules/ \
      2>/dev/null || true)
RUN ln -sf node /usr/local/bin/nodejs

# Keep image metadata consistent with the overlaid runtime.
ENV NODE_VERSION=22.23.4

# Fail if the final runtime's Node does not match the repository pin.
COPY .nvmrc /tmp/qwenpaw-node-version
RUN expected_version="v$(tr -d '[:space:]' < /tmp/qwenpaw-node-version)" \
  && actual_version="$(node --version)" \
  && if [ "${actual_version}" != "${expected_version}" ]; then \
       echo "Node version mismatch: expected ${expected_version}, got ${actual_version}" >&2; \
       exit 1; \
     fi \
  && rm /tmp/qwenpaw-node-version

# Install Creator's editing, media-probing, and GIS system dependencies.
# These are not included in the official QwenPaw image.
# Replace default Debian mirror with Aliyun mirror for faster downloads in China.
RUN sed -i 's|http://deb.debian.org|https://mirrors.aliyun.com|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
    sed -i 's|http://deb.debian.org|https://mirrors.aliyun.com|g' /etc/apt/sources.list 2>/dev/null; \
    apt-get update && apt-get install -y --fix-missing jq ffmpeg libgeos-dev \
  && rm -rf /var/lib/apt/lists/* \
  && apt-get clean

# -----------------------------------------------------------------------------
# Bundle Creator plugin into the image.
# -----------------------------------------------------------------------------
COPY plugins/apps/qwenpaw-creator /app/bundled-plugins/qwenpaw-creator

# Optional skill bundle, injected at build time only: CI (or a local build
# script) unpacks the released skill zip into skill-bundle/ before
# `docker build`. The committed .gitkeep keeps this COPY valid when the
# bundle is absent, so plain builds still succeed and simply ship without it.
COPY plugins/apps/qwenpaw-creator/skill-bundle/ /tmp/creator-skill-bundle/
RUN if [ -f /tmp/creator-skill-bundle/SKILL.md ]; then \
      mkdir -p /app/bundled-plugins/qwenpaw-creator/backend/skills/creator-template-factory && \
      cp -a /tmp/creator-skill-bundle/. /app/bundled-plugins/qwenpaw-creator/backend/skills/creator-template-factory/ && \
      echo "✓ skill bundle injected: creator-template-factory"; \
    else \
      echo "· no skill bundle in build context; image ships without it"; \
    fi && \
    rm -f /app/bundled-plugins/qwenpaw-creator/backend/skills/creator-template-factory/.gitkeep && \
    rm -rf /tmp/creator-skill-bundle /app/bundled-plugins/qwenpaw-creator/skill-bundle

# Copy Creator UI build artifacts from Stage 1.
# Vite outputs to dist/app/ (SPA files) and package-plugin.mjs generates
# dist/index.js (plugin entry wrapper). Copy the full dist/ so both are included.
COPY --from=creator-ui-builder /app/plugin/ui/dist/ /app/bundled-plugins/qwenpaw-creator/ui/dist/

# Install Creator Python dependencies into the existing venv.
# Extract hostname from PYPI_INDEX_URL for --trusted-host (strip protocol and path).
RUN PYPI_HOST=$(echo "${PYPI_INDEX_URL}" | sed -E 's|https?://([^/]+).*|\1|') && \
    uv pip install --no-cache-dir \
    --index-url "${PYPI_INDEX_URL}" \
    --trusted-host "${PYPI_HOST}" \
    -r /app/bundled-plugins/qwenpaw-creator/requirements.txt

# Sampling profiler, shipped in the image so a live container can be profiled
# without pip-installing into a running service. It reads another process's
# memory, so the container must also start with --cap-add=SYS_PTRACE; without
# that capability py-spy fails with EPERM, which is the only failure mode.
RUN PYPI_HOST=$(echo "${PYPI_INDEX_URL}" | sed -E 's|https?://([^/]+).*|\1|') && \
    uv pip install --no-cache-dir \
    --index-url "${PYPI_INDEX_URL}" \
    --trusted-host "${PYPI_HOST}" \
    py-spy

# Creator's document reader renders HTML sources through Playwright. The base
# image already ships a system Chromium and exports
# PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH, which the web renderer honours via
# executable_path, so the image needs no browser download of its own. Local
# (non-Docker) installs must run `python -m playwright install chromium` once,
# as requirements.txt notes.

# Override entrypoint to auto-install Creator plugin on startup.
COPY --chmod=755 plugins/apps/qwenpaw-creator/entrypoint.sh /entrypoint-creator.sh

# Health check: verify the app is responding on the configured port.
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
  CMD curl -f http://localhost:${QWENPAW_PORT:-8088}/ || exit 1

CMD ["/entrypoint-creator.sh"]
