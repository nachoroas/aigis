# Imagen del sandbox con OpenCode sobre la imagen base de AIgis.
# Construir (desde la raíz del repo), después de la base:
#   docker build -t aigis-sandbox:local sandbox
#   docker build -t aigis-sandbox-opencode:local -f sandbox/opencode.Dockerfile sandbox
# `aigis run --agent opencode` las construye solo si faltan.
ARG BASE=aigis-sandbox:local
FROM ${BASE}

ARG OPENCODE_VERSION=1.19.6
USER root
RUN npm install -g "opencode-ai@${OPENCODE_VERSION}" \
 && npm cache clean --force \
 && opencode --version
USER agent
