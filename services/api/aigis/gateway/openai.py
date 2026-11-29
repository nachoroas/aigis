"""Rutas compatibles con OpenAI: /v1/responses, /v1/chat/completions y /v1/models.

Mismo contrato que /v1/messages: la caja manda su token de corrida como Bearer, el
gateway lo cambia por la key del upstream, recorta la salida para que quepa en el saldo y
cobra según el `usage` que devuelve la API.

Las herramientas hosteadas (web_search, file_search, code_interpreter, computer_use, mcp,
image_generation) corren en los servidores del proveedor y harían peticiones externas por
fuera de la caja: serían un canal de salida para el gemelo bajo. Se quitan del body; las
herramientas de función del cliente pasan.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .config import GatewaySettings
from .pricing import PriceTable, Usage
from .tokens import Denied, Reservation, TokenStore

log = logging.getLogger("aigis.gateway")

FORWARD_REQ = ("content-type", "accept")
FORWARD_RESP = ("content-type", "x-request-id", "retry-after", "openai-processing-ms")
_HOSTED = re.compile(r"^(web_search|file_search|code_interpreter|computer|image_generation|mcp|connector)")


def sanitize_openai(body: dict) -> dict:
    tools = body.get("tools")
    if isinstance(tools, list):
        body["tools"] = [t for t in tools if not (isinstance(t, dict) and _HOSTED.match(str(t.get("type", ""))))]
        if not body["tools"]:
            body.pop("tools")
    tc = body.get("tool_choice")
    if isinstance(tc, dict) and _HOSTED.match(str(tc.get("type", ""))):
        body.pop("tool_choice")
    # background: el upstream sigue trabajando después de que la caja corta; sin cobro seguro
    body.pop("background", None)
    return body


def usage_from(raw: dict | None) -> Usage:
    """`usage` de Responses (input_tokens/output_tokens) o de Chat (prompt/completion)."""
    u = Usage()
    if not isinstance(raw, dict):
        return u
    inp = raw.get("input_tokens", raw.get("prompt_tokens"))
    out = raw.get("output_tokens", raw.get("completion_tokens"))
    det = raw.get("input_tokens_details") or raw.get("prompt_tokens_details") or {}
    cached = det.get("cached_tokens") if isinstance(det, dict) else 0
    cached = cached if isinstance(cached, int) and cached >= 0 else 0
    if isinstance(inp, int) and inp >= 0:
        u.input_tokens = max(inp - cached, 0)
        u.cache_read_input_tokens = cached
    if isinstance(out, int) and out >= 0:
        u.output_tokens = out
    return u


class OpenAISSE:
    """Lee el stream (Responses o Chat) a medida que pasa y junta el usage final."""

    def __init__(self) -> None:
        self.buf = b""
        self.usage = Usage()
        self.model: str | None = None
        self.done = False

    def feed(self, chunk: bytes) -> None:
        self.buf += chunk.replace(b"\r\n", b"\n")
        while b"\n\n" in self.buf:
            frame, self.buf = self.buf.split(b"\n\n", 1)
            data = b"\n".join(l[5:].lstrip() for l in frame.split(b"\n") if l.startswith(b"data:"))
            if not data:
                continue
            if data.strip() == b"[DONE]":
                self.done = True
                continue
            try:
                ev = json.loads(data)
            except ValueError:
                continue
            t = ev.get("type")
            if t in ("response.completed", "response.incomplete", "response.failed"):
                resp = ev.get("response") or {}
                self.model = resp.get("model") or self.model
                self.usage = usage_from(resp.get("usage"))
                self.done = True
            elif "choices" in ev:  # chunk de Chat
                self.model = ev.get("model") or self.model
                if ev.get("usage"):
                    self.usage = usage_from(ev["usage"])


def register_openai_routes(app: FastAPI, s: GatewaySettings, store: TokenStore, prices: PriceTable, *,
                           bearer: Callable[[Request], str], lane_of: Callable[..., str],
                           read_json: Callable, api_error: Callable[..., JSONResponse],
                           log_call: Callable[..., None]) -> None:

    def enabled() -> JSONResponse | None:
        if not s.openai_upstream_api_key.get_secret_value():
            return api_error(503, "api_error", "gateway sin upstream OpenAI: falta GATEWAY_OPENAI_UPSTREAM_API_KEY")
        return None

    def headers(req: Request) -> dict[str, str]:
        h = {k: req.headers[k] for k in FORWARD_REQ if k in req.headers}
        h["authorization"] = f"Bearer {s.openai_upstream_api_key.get_secret_value()}"
        return h

    def resp_headers(r: httpx.Response) -> dict[str, str]:
        return {k: r.headers[k] for k in FORWARD_RESP if k in r.headers}

    def failed(status: int, content: bytes, h: dict[str, str]) -> Response:
        if status in (401, 403):
            log.error("upstream OpenAI rechazó la key del gateway (status %d)", status)
            return api_error(502, "api_error", "el gateway no pudo autenticarse con el upstream")
        return Response(content=content, status_code=status, headers=h)

    async def proxy(req: Request, path: str, out_field: tuple[str, ...]):
        if (e := enabled()) is not None:
            return e
        try:
            rec = store.authenticate(bearer(req))
        except Denied as d:
            return api_error(d.status, d.kind, d.message)
        parsed = await read_json(req)
        if isinstance(parsed, JSONResponse):
            return parsed
        body, nbytes = parsed
        if s.openai_model:
            body["model"] = s.openai_model
        model = str(body.get("model") or "")
        if not model:
            return api_error(400, "invalid_request_error", "falta model")
        sanitize_openai(body)
        lane = lane_of(rec, req)

        in_cost = prices.worst_case_input(model, nbytes)
        out_tok = prices.output_per_token(model, nbytes)
        room = rec.remaining_usd - in_cost
        fit = math.floor(room / out_tok) if room > 0 else 0
        field = next((f for f in out_field if isinstance(body.get(f), int) and body[f] > 0), None)
        asked = body[field] if field else 8192
        if fit < min(asked, s.min_output_tokens):
            rec.cut = "budget"
            log.warning("corte por presupuesto run=%s lane=%s", rec.run_id, lane)
            return api_error(402, "billing_error", f"tope de gasto del token alcanzado (USD {rec.budget_usd:.2f})")
        max_out = min(asked, fit)
        for f in out_field:
            body.pop(f, None)
        # Se respeta el campo que mandó el cliente: no todos los upstreams aceptan los dos
        body[field or out_field[0]] = max_out
        try:
            res = await store.reserve(rec, lane, in_cost + max_out * out_tok, s.max_requests)
        except Denied as d:
            return api_error(d.status, d.kind, d.message)

        url = f"{s.openai_base}/v1/{path}"
        if body.get("stream"):
            if path == "chat/completions":
                body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}
            return await stream(res, model, url, headers(req), body)
        try:
            r = await app.state.http.post(url, json=body, headers=headers(req))
        except httpx.HTTPError as e:
            await store.release(res)
            log.error("upstream OpenAI inalcanzable: %s", type(e).__name__)
            return api_error(502, "api_error", "upstream inalcanzable")
        if r.status_code >= 400:
            await store.release(res)
            return failed(r.status_code, r.content, resp_headers(r))
        try:
            data: Any = r.json()
            u, used = usage_from(data.get("usage")), data.get("model") or model
            cost = prices.cost(used, u)
        except (ValueError, AttributeError):
            u, used, cost = Usage(), model, res.amount
        await store.settle(res, u, cost)
        log_call(rec, lane, used, u, cost, stream=False)
        return Response(content=r.content, status_code=r.status_code, headers=resp_headers(r))

    async def stream(res: Reservation, model: str, url: str, h: dict, body: dict):
        http: httpx.AsyncClient = app.state.http
        try:
            r = await http.send(http.build_request("POST", url, json=body, headers=h), stream=True)
        except httpx.HTTPError as e:
            await store.release(res)
            log.error("upstream OpenAI inalcanzable: %s", type(e).__name__)
            return api_error(502, "api_error", "upstream inalcanzable")
        if r.status_code >= 400:
            content = await r.aread()
            await r.aclose()
            await store.release(res)
            return failed(r.status_code, content, resp_headers(r))
        parser = OpenAISSE()

        async def relay() -> AsyncIterator[bytes]:
            try:
                async for chunk in r.aiter_bytes():
                    parser.feed(chunk)
                    yield chunk
            finally:
                await r.aclose()
                used = parser.model or model
                cost = prices.cost(used, parser.usage)
                if not parser.done:
                    cost = max(cost, res.amount)
                await store.settle(res, parser.usage, cost)
                log_call(res.rec, res.lane, used, parser.usage, cost, stream=True, complete=parser.done)

        out = resp_headers(r)
        out.setdefault("content-type", "text/event-stream")
        out["cache-control"] = "no-cache"
        out["x-accel-buffering"] = "no"
        return StreamingResponse(relay(), status_code=r.status_code, headers=out)

    @app.post("/v1/responses")
    async def responses(req: Request):
        return await proxy(req, "responses", ("max_output_tokens",))

    @app.post("/v1/chat/completions")
    async def chat(req: Request):
        return await proxy(req, "chat/completions", ("max_tokens", "max_completion_tokens"))

    @app.get("/v1/models")
    async def models(req: Request):
        """Lista de modelos: la fija si hay openai_model, si no la del upstream (un GET sin cuerpo)."""
        if (e := enabled()) is not None:
            return e
        try:
            store.authenticate(bearer(req))
        except Denied as d:
            return api_error(d.status, d.kind, d.message)
        if s.openai_model:
            return {"object": "list", "data": [{"id": s.openai_model, "object": "model", "owned_by": "aigis"}]}
        try:
            r = await app.state.http.get(f"{s.openai_base}/v1/models", headers=headers(req))
        except httpx.HTTPError:
            return api_error(502, "api_error", "upstream inalcanzable")
        if r.status_code >= 400:
            return failed(r.status_code, r.content, resp_headers(r))
        return Response(content=r.content, status_code=r.status_code, headers=resp_headers(r))
