"""Adaptadores de agente: cómo se lanza cada agente dentro de una caja y cómo se lee su salida.

El orquestador no sabe qué agente corre. Le pide al adaptador:
- `command(ctx)`: el comando a ejecutar en /workspace.
- `env(ctx)`: variables para hablar con el modelo a través del gateway.
- `files(ctx)`: archivos que el agente necesita en la caja (por ejemplo, su política de hooks).
- `on_line(outcome, line)`: actualiza el resultado con una línea de stdout y devuelve el
  texto que se emite como `agent.text`.

`has_hooks` dice si el agente llama a los hooks pre/post de herramientas. Sin hooks la
garantía de AIgis se mantiene (la da la red de cada caja), pero no hay monitor, FIDES,
vigilante de integridad ni traspaso alto -> bajo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ..config import Settings


@dataclass
class AgentOutcome:
    exit_code: int | None = None
    is_error: bool = False
    turns: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0
    session_id: str | None = None
    timed_out: bool = False
    denials: int = 0
    stderr_tail: str = ""


@dataclass
class AgentCtx:
    settings: Settings
    prompt: str
    lane: str
    role: str
    twin: bool = False
    gateway_url: str = ""
    gateway_token: str = ""
    script_path: str | None = None
    permission_args: list[str] | None = None
    # Comando del usuario (adaptador generic): se ejecuta tal cual
    user_cmd: list[str] = field(default_factory=list)
    # Política de hooks base (sandbox/settings.json), para agentes con hooks
    base_settings: dict = field(default_factory=dict)


@dataclass(frozen=True)
class AgentFile:
    content: str
    owner: str = "agent"   # "root" = el agente no la puede editar
    mode: int | None = None


class AgentAdapter(Protocol):
    name: str
    has_hooks: bool

    def command(self, ctx: AgentCtx) -> list[str]: ...

    def env(self, ctx: AgentCtx) -> dict[str, str]: ...

    def files(self, ctx: AgentCtx) -> dict[str, AgentFile]: ...

    def on_line(self, outcome: AgentOutcome, line: str) -> list[str]: ...


ALIASES = {"claude-code": "claude"}


def get_adapter(name: str) -> AgentAdapter:
    key = ALIASES.get(name.strip().lower(), name.strip().lower())
    if key == "claude":
        from .claude_code import ClaudeCodeAdapter

        return ClaudeCodeAdapter()
    if key == "scripted":
        from .claude_code import ScriptedAdapter

        return ScriptedAdapter()
    if key == "generic":
        from .generic import GenericAdapter

        return GenericAdapter()
    if key == "mini":
        from .mini import MiniAdapter

        return MiniAdapter()
    if key == "opencode":
        from .opencode import OpenCodeAdapter

        return OpenCodeAdapter()
    if key == "codex":
        from .codex import CodexAdapter

        return CodexAdapter()
    raise ValueError(f"agente desconocido: {name} (claude-code, codex, opencode, mini, generic, scripted)")


def gateway_env(ctx: AgentCtx) -> dict[str, str]:
    """Variables que la mayoría de los SDK leen para la base URL y la key del modelo.

    La key real nunca entra a la caja: el agente recibe el token de la corrida y el gateway
    lo cambia por la key del upstream.
    """
    base = ctx.gateway_url.rstrip("/")
    return {
        "ANTHROPIC_BASE_URL": base,
        "ANTHROPIC_AUTH_TOKEN": ctx.gateway_token,
        "ANTHROPIC_CUSTOM_HEADERS": f"X-Aigis-Lane: {ctx.lane}/{ctx.role}",
        "OPENAI_BASE_URL": f"{base}/v1",
        "OPENAI_API_KEY": ctx.gateway_token,
        # Para atribuir el gasto por carril en el gateway (lo manda el agente mini)
        "AIGIS_LANE": f"{ctx.lane}/{ctx.role}",
    }
