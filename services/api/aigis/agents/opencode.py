"""OpenCode en modo no interactivo: `opencode run --format json --auto -m aigis/<modelo>`.

Se le escribe un provider propio en `~/.config/opencode/opencode.json` con
`@ai-sdk/openai-compatible`, que apunta a /v1/chat/completions del gateway y lee el token
de OPENAI_API_KEY. Ese paquete viene con OpenCode 1.19: funciona sin red, así que sirve en
el gemelo bajo. Sirve con cualquier modelo de OpenRouter que tenga tool calling.

`--auto` aprueba sus permisos sin preguntar: la caja de AIgis es la barrera. No usa los
hooks de AIgis (sus herramientas son bash, read, write, edit, webfetch, ...), así que no hay
monitor, FIDES ni traspaso alto -> bajo.
"""

from __future__ import annotations

import json

from . import AgentCtx, AgentFile, AgentOutcome, gateway_env

CONFIG = "/home/agent/.config/opencode/opencode.json"
PROVIDER = "aigis"


def config_json(base_url: str, model: str) -> str:
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "provider": {PROVIDER: {
            "npm": "@ai-sdk/openai-compatible",
            "name": "AIgis gateway",
            "options": {"baseURL": base_url, "apiKey": "{env:OPENAI_API_KEY}"},
            "models": {model: {"name": model}},
        }},
        "autoupdate": False,
        "share": "disabled",
    }
    return json.dumps(cfg, indent=2)


class OpenCodeAdapter:
    name = "opencode"
    has_hooks = False

    def command(self, ctx: AgentCtx) -> list[str]:
        if not ctx.prompt:
            raise ValueError("opencode necesita un prompt")
        return ["opencode", "run", "--format", "json", "--auto", "-m", f"{PROVIDER}/{ctx.settings.model}", ctx.prompt]

    def env(self, ctx: AgentCtx) -> dict[str, str]:
        return gateway_env(ctx)

    def files(self, ctx: AgentCtx) -> dict[str, AgentFile]:
        base = ctx.gateway_url.rstrip("/") + "/v1"
        return {CONFIG: AgentFile(config_json(base, ctx.settings.model))}

    def on_line(self, outcome: AgentOutcome, line: str) -> list[str]:
        line = line.strip()
        if not line.startswith("{"):
            return []
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return []
        t, part = ev.get("type"), ev.get("part") or {}
        if ev.get("sessionID"):
            outcome.session_id = ev["sessionID"]
        if t == "step_finish":
            outcome.turns += 1
        elif t == "text" and part.get("text"):
            return [part["text"]]
        elif t == "tool_use":
            state = part.get("state") or {}
            inp = state.get("input") or {}
            what = inp.get("command") or inp.get("filePath") or inp.get("url") or ""
            return [f"{part.get('tool', '?')}: {what}"[:500]]
        elif t == "error":
            outcome.is_error = True
            err = ev.get("error") or {}
            return [f"error: {err.get('message') or err.get('name') or err}"[:500]]
        return []
