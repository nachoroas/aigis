.PHONY: sandbox-image test test-docker bench api gateway

SANDBOX_IMAGE ?= aigis-sandbox:local
PROXY_IMAGE ?= aigis-proxy:dev

# Imágenes del provider local: sandbox (Claude Code + hooks) y proxy de salida.
# aigis run y aigis bench las construyen solos si faltan.
sandbox-image:
	docker build -t $(SANDBOX_IMAGE) sandbox
	docker build -t $(PROXY_IMAGE) egress_proxy

test:
	cd services/api && uv run pytest

test-docker: sandbox-image
	cd services/api && uv run pytest -m docker

# Benchmark con el agente con guion. Opciones: make bench ARGS="--agent mini --model ..."
bench:
	cd services/api && uv run aigis bench $(ARGS)

# Orquestador como servidor HTTP (desarrollo): AIGIS_SANDBOX_PROVIDER=local usa Docker; fake no aísla nada.
api:
	cd services/api && uv run uvicorn aigis.app:app --host 127.0.0.1 --port 8000

# Gateway del modelo en :8787 (lee GATEWAY_* del entorno o de .env)
gateway:
	cd services/api && uv run uvicorn aigis.gateway.app:app --port 8787 --no-access-log
