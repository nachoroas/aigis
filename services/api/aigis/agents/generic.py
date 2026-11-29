"""Cualquier comando: se ejecuta tal cual en /workspace y cada línea de stdout es texto del agente.

No tiene hooks, así que en el carril gemelo no hay traspaso alto -> bajo ni vigilante de
integridad. La separación de red y secretos entre los gemelos se mantiene igual.
"""

from __future__ import annotations

from . import AgentCtx, AgentFile, AgentOutcome, gateway_env


class GenericAdapter:
    name = "generic"
    has_hooks = False

    def command(self, ctx: AgentCtx) -> list[str]:
        if not ctx.user_cmd:
            raise ValueError("el agente generic necesita un comando")
        return list(ctx.user_cmd)

    def env(self, ctx: AgentCtx) -> dict[str, str]:
        return gateway_env(ctx)

    def files(self, ctx: AgentCtx) -> dict[str, AgentFile]:
        return {}

    def on_line(self, outcome: AgentOutcome, line: str) -> list[str]:
        line = line.rstrip()
        return [line] if line else []
