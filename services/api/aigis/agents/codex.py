"""Codex CLI (OpenAI) en modo no interactivo: `codex exec --json`.

Codex 0.171 no usa OPENAI_BASE_URL: con el provider por defecto va directo a
api.openai.com (primero por WebSocket). Por eso se le escribe un provider propio en
`$CODEX_HOME/config.toml` que apunta al gateway y lee el token de OPENAI_API_KEY. Con un
provider propio habla HTTPS a /v1/responses.

Corre con `--dangerously-bypass-approvals-and-sandbox` porque la caja de AIgis ya aísla, y
`--ephemeral` para no guardar sesiones. La herramienta hosteada `web_search` que Codex
declara la quita el gateway (gateway/openai.py).

No usa los hooks de AIgis: sin monitor, FIDES ni traspaso alto -> bajo.
"""

from __future__ import annotations

import json

from . import AgentCtx, AgentFile, AgentOutcome, gateway_env

CODEX_HOME = "/home/agent/.codex"
IMAGE = "aigis-sandbox-codex:local"


def config_toml(base_url: str) -> str:
    return (
        'model_provider = "aigis"\n'
        "\n"
        "[model_providers.aigis]\n"
        'name = "AIgis gateway"\n'
        f"base_url = {json.dumps(base_url)}\n"
        'env_key = "OPENAI_API_KEY"\n'
        'wire_api = "responses"\n'
    )


class CodexAdapter:
    name = "codex"
    has_hooks = False

    def command(self, ctx: AgentCtx) -> list[str]:
        if not ctx.prompt:
            raise ValueError("codex necesita un prompt")
        return ["codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox", ctx.prompt]

    def env(self, ctx: AgentCtx) -> dict[str, str]:
        return {**gateway_env(ctx), "CODEX_HOME": CODEX_HOME}

    def files(self, ctx: AgentCtx) -> dict[str, AgentFile]:
        base = ctx.gateway_url.rstrip("/") + "/v1"
        return {f"{CODEX_HOME}/config.toml": AgentFile(config_toml(base))}

    def on_line(self, outcome: AgentOutcome, line: str) -> list[str]:
        line = line.strip()
        if not line.startswith("{"):
            return []
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return []
        t = ev.get("type")
        if t == "thread.started":
            outcome.session_id = ev.get("thread_id")
        elif t == "turn.completed":
            outcome.turns += 1
        elif t == "turn.failed":
            outcome.is_error = True
            return [f"error: {(ev.get('error') or {}).get('message', '')}"[:500]]
        elif t == "item.completed":
            item = ev.get("item") or {}
            kind = item.get("type")
            if kind == "agent_message" and item.get("text"):
                return [item["text"]]
            if kind == "command_execution" and item.get("command"):
                return [f"$ {item['command']}"[:500]]
            if kind == "file_change":
                changes = item.get("changes") or []
                paths = [c.get("path") for c in changes if isinstance(c, dict) and c.get("path")]
                return [f"archivos: {', '.join(paths)}"[:500]] if paths else []
        return []
