"""Compatibilidad: lo de Claude Code vive ahora en `aigis.agents` (un adaptador por agente)."""

from __future__ import annotations

from .agents import AgentCtx, AgentOutcome, get_adapter
from .agents.claude_code import TWIN_APPEND, apply_result, parse_line, texts_from
from .config import Settings

__all__ = ["TWIN_APPEND", "AgentOutcome", "apply_result", "build_command", "parse_line", "texts_from"]


def build_command(settings: Settings, prompt: str, *, twin: bool, script_path: str | None,
                  permission_args: list[str] | None = None) -> list[str]:
    ctx = AgentCtx(settings=settings, prompt=prompt, lane="", role="", twin=twin, script_path=script_path,
                   permission_args=permission_args)
    return get_adapter(settings.agent).command(ctx)
