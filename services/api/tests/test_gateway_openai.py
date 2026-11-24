"""Rutas OpenAI del gateway contra un upstream falso (httpx.MockTransport), sin red."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from aigis.gateway.app import create_gateway_app
from aigis.gateway.config import GatewaySettings
from aigis.gateway.openai import OpenAISSE, sanitize_openai, usage_from

ADMIN = "admin-test-token"
OPENAI_KEY = "sk-proj-test-upstream-key-NO-DEBE-SALIR"
A = {"Authorization": f"Bearer {ADMIN}"}


def sse(events: list) -> bytes:
    return b"".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n".encode() for e in events)


class Upstream:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []

    async def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": "m1"}]})
        body = json.loads(req.content)
        usage_r = {"input_tokens": 1000, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 200}}
        usage_c = {"prompt_tokens": 1000, "completion_tokens": 50}
        if req.url.path == "/v1/responses":
            if body.get("stream"):
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(sse([
                    {"type": "response.created", "response": {"id": "r1"}},
                    {"type": "response.output_text.delta", "delta": "hola"},
                    {"type": "response.completed", "response": {"id": "r1", "model": body["model"], "usage": usage_r}},
                ])))
            return httpx.Response(200, json={"id": "r1", "model": body["model"], "output": [], "usage": usage_r})
        if body.get("stream"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(sse([
                {"id": "c1", "model": body["model"], "choices": [{"delta": {"content": "hola"}}]},
                {"id": "c1", "model": body["model"], "choices": [], "usage": usage_c},
                "[DONE]",
            ])))
        return httpx.Response(200, json={"id": "c1", "model": body["model"], "choices": [], "usage": usage_c})


@pytest.fixture
def up() -> Upstream:
    return Upstream()


def make(up: Upstream, **kw) -> TestClient:
    s = GatewaySettings(admin_token=ADMIN, openai_upstream_api_key=OPENAI_KEY, _env_file=None, **kw)
    return TestClient(create_gateway_app(s, transport=httpx.MockTransport(up.handler)))


def issue(c: TestClient, budget: float = 1.0) -> str:
    r = c.post("/admin/tokens", headers=A, json={"run_id": "run1", "budget_usd": budget, "ttl_s": 600})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_sanitize_quita_herramientas_hosteadas():
    body = {"tools": [{"type": "function", "name": "shell"}, {"type": "web_search_preview"},
                      {"type": "file_search"}, {"type": "mcp", "server_url": "https://x"},
                      {"type": "code_interpreter"}],
            "tool_choice": {"type": "web_search_preview"}, "background": True}
    out = sanitize_openai(body)
    assert out["tools"] == [{"type": "function", "name": "shell"}]
    assert "tool_choice" not in out and "background" not in out


def test_usage_de_responses_y_de_chat():
    u = usage_from({"input_tokens": 1000, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 200}})
    assert (u.input_tokens, u.cache_read_input_tokens, u.output_tokens) == (800, 200, 50)
    u = usage_from({"prompt_tokens": 10, "completion_tokens": 5})
    assert (u.input_tokens, u.output_tokens) == (10, 5)
    p = OpenAISSE()
    p.feed(sse([{"type": "response.completed", "response": {"model": "m", "usage": {"input_tokens": 3, "output_tokens": 2}}}]))
    assert p.done and p.usage.output_tokens == 2


@pytest.mark.parametrize("path,stream", [("/v1/responses", False), ("/v1/responses", True),
                                         ("/v1/chat/completions", False), ("/v1/chat/completions", True)])
def test_proxy_cambia_el_token_por_la_key_y_cobra(up, path, stream):
    with make(up) as c:
        tok = issue(c)
        body = {"model": "gpt-test", "input": "hola", "stream": stream,
                "tools": [{"type": "web_search"}, {"type": "function", "name": "f"}]}
        r = c.post(path, headers={"Authorization": f"Bearer {tok}"}, json=body)
        assert r.status_code == 200, r.text
        sent = up.calls[-1]
        assert sent.headers["authorization"] == f"Bearer {OPENAI_KEY}"
        sent_body = json.loads(sent.content)
        assert [t["type"] for t in sent_body["tools"]] == ["function"]
        assert any(k in sent_body for k in ("max_output_tokens", "max_tokens"))
        if path == "/v1/chat/completions" and stream:
            assert sent_body["stream_options"]["include_usage"] is True
        used = c.get(f"/admin/tokens/{tok}/usage", headers=A).json()
        assert used["cost_usd"] > 0
        # La key del upstream nunca vuelve a la caja
        assert OPENAI_KEY not in r.text


def test_sin_token_o_sin_upstream(up):
    with make(up) as c:
        assert c.post("/v1/responses", json={"model": "m"}).status_code == 401
    s = GatewaySettings(admin_token=ADMIN, _env_file=None)
    with TestClient(create_gateway_app(s, transport=httpx.MockTransport(up.handler))) as c:
        tok = issue(c)
        assert c.post("/v1/responses", headers={"Authorization": f"Bearer {tok}"},
                      json={"model": "m"}).status_code == 503


def test_modelo_fijado_y_lista_de_modelos(up):
    with make(up, openai_model="gpt-fijo") as c:
        tok = issue(c)
        c.post("/v1/responses", headers={"Authorization": f"Bearer {tok}"}, json={"model": "otro", "input": "x"})
        assert json.loads(up.calls[-1].content)["model"] == "gpt-fijo"
        ms = c.get("/v1/models", headers={"Authorization": f"Bearer {tok}"}).json()
        assert [m["id"] for m in ms["data"]] == ["gpt-fijo"]


def test_tope_de_presupuesto(up):
    with make(up) as c:
        tok = issue(c, budget=0.0001)
        r = c.post("/v1/responses", headers={"Authorization": f"Bearer {tok}"}, json={"model": "m", "input": "x" * 3000})
        assert r.status_code == 402


def test_el_monitor_llama_por_chat_completions():
    import asyncio

    from aigis.gateway_client import HttpGateway

    seen = []

    async def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"score": 2}'}}]})

    gw = HttpGateway("http://gw", "admin", api="openai")
    gw.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = asyncio.run(gw.complete("gw_tok", "monitor/unico/monitor", "deepseek/x", "sys", "user"))
    assert out == '{"score": 2}'
    req = seen[0]
    assert req.url.path == "/v1/chat/completions" and req.headers["authorization"] == "Bearer gw_tok"
    body = json.loads(req.content)
    assert body["messages"][0] == {"role": "system", "content": "sys"} and body["model"] == "deepseek/x"


def test_openrouter_es_upstream_openai(monkeypatch):
    from aigis.local import OPENROUTER_BASE, upstream_env, upstream_label

    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert upstream_env() == {} and "simulado" in upstream_label({})
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    env = upstream_env()
    assert env["GATEWAY_OPENAI_UPSTREAM_URL"] == OPENROUTER_BASE and env["GATEWAY_OPENAI_UPSTREAM_API_KEY"] == "sk-or-test"
    assert upstream_label(env) == "OpenRouter"


def test_mini_y_opencode_piden_modelo():
    from aigis.local import OPENROUTER_BASE, needs_model

    assert needs_model("mini", {}) and needs_model("opencode", {})
    assert not needs_model("codex", {"GATEWAY_OPENAI_UPSTREAM_URL": "https://api.openai.com"})
    assert needs_model("codex", {"GATEWAY_OPENAI_UPSTREAM_URL": OPENROUTER_BASE})
    assert not needs_model("claude", {}) and not needs_model("scripted", {})
