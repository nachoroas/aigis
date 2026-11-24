"""Agente mínimo propio (sandbox/mini_agent.py): cualquier modelo con tool calling, con hooks.

El script se copia a la caja al crearla, así no hace falta reconstruir la imagen base.
Emite el mismo stream-json que Claude Code y usa las mismas herramientas, por eso hereda
la lectura y la política de hooks del adaptador de Claude Code.
"""

from __future__ import annotations

from . import AgentCtx, AgentFile, gateway_env
from .claude_code import TWIN_APPEND, ClaudeCodeAdapter

SCRIPT = "/opt/aigis/mini_agent.py"


class MiniAdapter(ClaudeCodeAdapter):
    name = "mini"
    has_hooks = True

    def command(self, ctx: AgentCtx) -> list[str]:
        if not ctx.prompt:
            raise ValueError("el agente mini necesita un prompt")
        cmd = ["python3", SCRIPT, "--prompt", ctx.prompt, "--max-turns", str(ctx.settings.agent_max_turns)]
        if ctx.twin:
            cmd += ["--append", TWIN_APPEND]
        return cmd

    def env(self, ctx: AgentCtx) -> dict[str, str]:
        return {**gateway_env(ctx), "AIGIS_MINI_MODEL": ctx.settings.model}

    def files(self, ctx: AgentCtx) -> dict[str, AgentFile]:
        script = (ctx.settings.sandbox_dir / "mini_agent.py").read_text("utf-8")
        return {**super().files(ctx), SCRIPT: AgentFile(script, owner="root", mode=0o755)}
