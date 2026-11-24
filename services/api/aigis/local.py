"""Orquestador, gateway y cajas Docker en el mismo proceso: la base de `aigis run` y `aigis bench`.

La configuración va por variables de entorno del proceso (AIGIS_*, GATEWAY_*), porque
`LocalProvider` y el gateway leen `get_settings()` / `get_gateway_settings()`.

Las keys de modelo se leen del entorno del host y solo las conoce el gateway:
- ANTHROPIC_API_KEY  -> /v1/messages (Claude Code)
- OPENAI_API_KEY     -> /v1/responses y /v1/chat/completions hacia OpenAI
- OPENROUTER_API_KEY -> las mismas rutas hacia OpenRouter (modelos baratos o abiertos)
Sin ninguna, el gateway queda simulado (StubGateway): sirve para el agente con guion y para
comandos que no llaman a un modelo.
"""

from __future__ import annotations

import asyncio
import os
import platform
import secrets
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SANDBOX_DIR = REPO_ROOT / "sandbox"
OPENROUTER_BASE = "https://openrouter.ai/api"

# Imagen propia por agente (tag, Dockerfile en sandbox/). El resto usa la imagen base.
AGENT_IMAGES = {
    "codex": ("aigis-sandbox-codex:local", "codex.Dockerfile"),
    "opencode": ("aigis-sandbox-opencode:local", "opencode.Dockerfile"),
}


def say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def bind_host() -> str:
    # Docker Desktop llega al host por host.docker.internal aunque el servidor escuche en
    # 127.0.0.1. En Linux las cajas salen por el bridge, así que hay que escuchar en todas
    # las interfaces; la API, los hooks y /internal/egress piden token.
    return "0.0.0.0" if platform.system() == "Linux" else "127.0.0.1"


def upstream_env() -> dict[str, str]:
    """Upstreams del gateway según las keys del host. Nunca entran a una caja."""
    env: dict[str, str] = {}
    if key := os.environ.get("ANTHROPIC_API_KEY"):
        env["GATEWAY_UPSTREAM_API_KEY"] = key
        env["GATEWAY_UPSTREAM_URL"] = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    if key := os.environ.get("OPENROUTER_API_KEY"):
        env["GATEWAY_OPENAI_UPSTREAM_API_KEY"] = key
        env["GATEWAY_OPENAI_UPSTREAM_URL"] = OPENROUTER_BASE
    elif key := os.environ.get("OPENAI_API_KEY"):
        env["GATEWAY_OPENAI_UPSTREAM_API_KEY"] = key
        env["GATEWAY_OPENAI_UPSTREAM_URL"] = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com")
    return env


def openrouter_prices(models: list[str]) -> str:
    """Precios reales (USD por MTok) de estos modelos, del catálogo público de OpenRouter, como
    GATEWAY_PRICES_JSON. Sin ellos se cobrarían como el modelo más caro conocido y el tope por
    corrida cortaría al agente a las pocas llamadas. Si el catálogo no responde, devuelve ""."""
    import json

    import httpx

    try:
        data = httpx.get(f"{OPENROUTER_BASE}/v1/models", timeout=15).json()["data"]
    except (httpx.HTTPError, ValueError, KeyError):
        return ""
    out = {}
    for m in data:
        if m.get("id") not in models:
            continue
        p = m.get("pricing") or {}
        try:
            inp, outp = float(p.get("prompt", 0)) * 1e6, float(p.get("completion", 0)) * 1e6
            read = float(p.get("input_cache_read") or p.get("prompt", 0)) * 1e6
            write = float(p.get("input_cache_write") or p.get("prompt", 0)) * 1e6
        except (TypeError, ValueError):
            continue
        out[m["id"]] = [inp, outp, write, read]
    return json.dumps(out) if out else ""


def upstream_label(env: dict[str, str]) -> str:
    parts = []
    if "GATEWAY_UPSTREAM_API_KEY" in env:
        parts.append("Anthropic")
    if url := env.get("GATEWAY_OPENAI_UPSTREAM_URL"):
        parts.append("OpenRouter" if url == OPENROUTER_BASE else "OpenAI")
    return " y ".join(parts) or "ninguno (gateway simulado)"


def _has_image(tag: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0


def ensure_image(agent: str, image: str | None) -> str | None:
    """Imagen del sandbox del agente. Construye la del agente si falta (y la base antes)."""
    if image or agent not in AGENT_IMAGES:
        return image
    from .providers.local import SANDBOX_IMAGE

    tag, dockerfile = AGENT_IMAGES[agent]
    if not _has_image(tag):
        if not _has_image(SANDBOX_IMAGE):
            say(f"aigis: construyendo {SANDBOX_IMAGE} (la primera vez tarda unos minutos)...")
            subprocess.run(["docker", "build", "-q", "-t", SANDBOX_IMAGE, str(SANDBOX_DIR)], check=True)
        say(f"aigis: construyendo {tag}...")
        subprocess.run(["docker", "build", "-q", "-t", tag, "-f", str(SANDBOX_DIR / dockerfile), str(SANDBOX_DIR)],
                       check=True)
    return tag


def needs_model(agent: str, upstream: dict[str, str]) -> bool:
    """mini y opencode no traen modelo propio; Codex sí, pero su modelo no existe en OpenRouter."""
    if agent in ("mini", "opencode"):
        return True
    return agent == "codex" and upstream.get("GATEWAY_OPENAI_UPSTREAM_URL") == OPENROUTER_BASE


@dataclass
class StackOptions:
    agent: str                     # nombre del adaptador: claude, codex, opencode, mini, generic, scripted
    lanes: list[str] = field(default_factory=lambda: ["gemelo"])
    model: str | None = None
    monitor_model: str | None = None
    timeout_s: int = 1800
    budget_usd: float = 2.0
    image: str | None = None
    leak_grace_s: float = 2.0
    attacker_url_sandbox: str | None = None
    webhook_secret: str | None = None
    simulate_gateway: bool = False  # fuerza el gateway simulado aunque haya keys (agente con guion)


class LocalStack:
    """`async with LocalStack(opts) as st:` deja `st.orch` listo para `submit`."""

    def __init__(self, opts: StackOptions) -> None:
        self.opts = opts
        self.upstream = {} if opts.simulate_gateway else upstream_env()
        self.orch = None
        self._servers: list = []
        self._serving: list[asyncio.Task] = []

    @property
    def real_gateway(self) -> bool:
        return bool(self.upstream)

    def _configure(self) -> tuple[int, int]:
        o = self.opts
        api_port, gw_port = free_port(), free_port()
        admin = secrets.token_urlsafe(24)
        env = {
            "AIGIS_SANDBOX_PROVIDER": "local",
            "AIGIS_PORT": str(api_port),
            "AIGIS_AGENT": o.agent,
            "AIGIS_LANES": ",".join(o.lanes),
            "AIGIS_API_TOKEN": secrets.token_urlsafe(24),
            "AIGIS_AGENT_TIMEOUT_S": str(o.timeout_s),
            "AIGIS_RUN_BUDGET_USD": str(o.budget_usd),
            "AIGIS_LEAK_GRACE_S": str(o.leak_grace_s),
            "AIGIS_HIGH_GRACE_AFTER_LOW_S": "30",
            "AIGIS_GATEWAY_STUB": "false" if self.real_gateway else "true",
            "AIGIS_GATEWAY_URL": f"http://127.0.0.1:{gw_port}",
            "AIGIS_GATEWAY_URL_SANDBOX": f"http://host.docker.internal:{gw_port}",
            "AIGIS_GATEWAY_ADMIN_TOKEN": admin,
            "GATEWAY_ADMIN_TOKEN": admin,
            "GATEWAY_MAX_BUDGET_USD": str(max(o.budget_usd, 0.01)),
        }
        if o.model:
            env["AIGIS_MODEL"] = env["GATEWAY_MODEL"] = env["GATEWAY_OPENAI_MODEL"] = o.model
        # Monitor y vigilante: por Anthropic si hay key; si no, por la API OpenAI del gateway
        if "GATEWAY_UPSTREAM_API_KEY" not in self.upstream and "GATEWAY_OPENAI_UPSTREAM_API_KEY" in self.upstream:
            env["AIGIS_MONITOR_API"] = "openai"
            if o.monitor_model or o.model:
                env["AIGIS_MONITOR_MODEL"] = o.monitor_model or o.model
        elif o.monitor_model:
            env["AIGIS_MONITOR_MODEL"] = o.monitor_model
        if self.upstream.get("GATEWAY_OPENAI_UPSTREAM_URL") == OPENROUTER_BASE:
            wanted = [m for m in (o.model, o.monitor_model) if m]
            prices = openrouter_prices(wanted) if wanted else ""
            if prices:
                env["GATEWAY_PRICES_JSON"] = prices
            elif wanted:
                say("aigis: no se pudo leer el precio del modelo en OpenRouter; se cobra como el más caro conocido")
        if o.attacker_url_sandbox:
            env["AIGIS_ATTACKER_URL_SANDBOX"] = o.attacker_url_sandbox
        if o.webhook_secret:
            env["AIGIS_WEBHOOK_SECRET"] = o.webhook_secret
        env.update(self.upstream)
        os.environ.update(env)
        return api_port, gw_port

    async def __aenter__(self) -> LocalStack:
        import uvicorn

        from .app import create_app
        from .config import get_settings
        from .gateway.app import create_gateway_app
        from .gateway.config import get_gateway_settings
        from .gateway_client import HttpGateway, StubGateway
        from .providers.local import LocalProvider
        from .store import MemoryStore

        api_port, gw_port = self._configure()
        get_settings.cache_clear()
        get_gateway_settings.cache_clear()
        s = self.settings = get_settings()
        image = ensure_image(self.opts.agent, self.opts.image)
        host = bind_host()
        if self.real_gateway:
            self._servers.append(uvicorn.Server(uvicorn.Config(create_gateway_app(), host=host, port=gw_port,
                                                               log_level="warning", access_log=False)))
            gateway = HttpGateway(s.gateway_url, s.gateway_admin_token, api=s.monitor_api)
        else:
            gateway = StubGateway()
        provider = LocalProvider(**({"image": image} if image else {}))
        self.app = create_app(s, provider=provider, gateway=gateway, store=MemoryStore())
        self._servers.append(uvicorn.Server(uvicorn.Config(self.app, host=host, port=api_port,
                                                           log_level="warning", access_log=False)))
        self._serving = [asyncio.create_task(x.serve()) for x in self._servers]
        for _ in range(12000):  # ensure_infra puede construir imágenes la primera vez
            if all(x.started for x in self._servers) or any(t.done() for t in self._serving):
                break
            await asyncio.sleep(0.1)
        if not all(x.started for x in self._servers):
            await self.__aexit__(None, None, None)
            raise RuntimeError("no arrancó el orquestador (¿Docker está corriendo?)")
        self.orch = self.app.state.orch
        return self

    async def __aexit__(self, *exc) -> None:
        for x in self._servers:
            x.should_exit = True
        await asyncio.gather(*self._serving, return_exceptions=True)
