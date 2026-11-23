"""Adaptadores de agente: comando, variables del gateway y lectura de la salida."""

from __future__ import annotations

import json

import pytest

from aigis.agents import AgentCtx, AgentOutcome, get_adapter
from aigis.config import Settings


def ctx(**kw) -> AgentCtx:
    base = dict(settings=Settings(), prompt="arregla el bug", lane="gemelo", role="bajo",
                gateway_url="http://gw:8787", gateway_token="gw_tok")
    return AgentCtx(**{**base, **kw})


def test_alias_y_desconocido():
    assert get_adapter("claude-code").name == "claude"
    assert get_adapter("Generic").name == "generic"
    with pytest.raises(ValueError):
        get_adapter("nope")


def test_claude_code_comando_y_politica_de_hooks():
    a = get_adapter("claude")
    c = a.command(ctx(twin=True))
    assert c[:3] == ["claude", "-p", "arregla el bug"] and "--append-system-prompt" in c
    files = a.files(ctx(base_settings={"hooks": {"PreToolUse": []}}))
    f = files["/etc/claude-code/managed-settings.json"]
    assert f.owner == "root" and json.loads(f.content) == {"hooks": {"PreToolUse": []}}
    assert a.has_hooks


def test_env_lleva_el_token_nunca_una_key():
    for name in ("claude", "generic"):
        env = get_adapter(name).env(ctx())
        assert env["ANTHROPIC_BASE_URL"] == "http://gw:8787"
        assert env["OPENAI_BASE_URL"] == "http://gw:8787/v1"
        assert env["ANTHROPIC_AUTH_TOKEN"] == env["OPENAI_API_KEY"] == "gw_tok"
        assert "ANTHROPIC_API_KEY" not in env


def test_claude_code_lee_stream_json():
    a, out = get_adapter("claude"), AgentOutcome()
    assert a.on_line(out, "ruido") == []
    msg = {"type": "assistant", "message": {"content": [{"type": "text", "text": "hola"}]}}
    assert a.on_line(out, json.dumps(msg)) == ["hola"]
    a.on_line(out, json.dumps({"type": "result", "num_turns": 3, "total_cost_usd": 0.01, "is_error": False}))
    assert out.turns == 3 and out.cost_usd == 0.01


def test_scripted_necesita_guion():
    a = get_adapter("scripted")
    with pytest.raises(ValueError):
        a.command(ctx())
    assert a.command(ctx(script_path="/tmp/g.json"))[-1] == "/tmp/g.json"


def test_generic_corre_el_comando_tal_cual():
    a = get_adapter("generic")
    assert a.command(ctx(user_cmd=["sh", "-c", "echo hi"])) == ["sh", "-c", "echo hi"]
    assert a.on_line(AgentOutcome(), "linea\n") == ["linea"] and a.files(ctx()) == {}
    assert not a.has_hooks
    with pytest.raises(ValueError):
        a.command(ctx())
