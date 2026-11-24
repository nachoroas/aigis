# Imagen del sandbox con Codex CLI (OpenAI) sobre la imagen base de AIgis.
# Construir (desde la raíz del repo), después de la base:
#   docker build -t aigis-sandbox:local sandbox
#   docker build -t aigis-sandbox-codex:local -f sandbox/codex.Dockerfile sandbox
# `aigis run --agent codex` las construye solo si faltan.
ARG BASE=aigis-sandbox:local
FROM ${BASE}

ARG CODEX_VERSION=0.171.0
USER root
RUN npm install -g "@openai/codex@${CODEX_VERSION}" \
 && npm cache clean --force \
 && codex --version
USER agent
