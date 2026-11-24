# Orquestador de AIgis (`services/api`)

El paquete `aigis`: el CLI (`aigis run` y `aigis bench`), el orquestador que corre las cajas y el gateway del modelo. El README de la raíz explica cómo usarlo; esta página es para quien trabaja en el código.

Una corrida tiene uno o más carriles. `aigis run` corre solo el carril de los gemelos (`gemelo`: alto y bajo) sobre tu repo. `aigis bench` corre además sin defensa, monitor y FIDES, sobre las tareas del benchmark. El diff del gemelo bajo se entrega si pasan los tests (cuando hay) y el escáner de secretos.

## Correr

Un solo juego de comandos para Windows, macOS y Linux, con [uv](https://docs.astral.sh/uv) (instala Python 3.12 y las dependencias del `uv.lock`):

```bash
cd services/api
uv sync                                   # una vez, o cuando cambie uv.lock
uv run aigis run --help                   # el CLI (ver el README de la raíz)
uv run pytest                             # tests con provider falso, sin Docker ni API
uv run pytest -m docker                   # aislamiento real: necesita Docker
```

Desde la raíz del repo: `make test`, `make test-docker` y `make bench`. `make api` levanta el orquestador como servidor HTTP, útil para depurar.

El orquestador se configura con variables `AIGIS_*` (ver `aigis/config.py`). `aigis run` y `aigis bench` las fijan solos (`aigis/local.py`). Para usarlo como servidor:

| Para | Variable o comando |
|---|---|
| Probar sin Docker | `AIGIS_SANDBOX_PROVIDER=fake` (no aísla nada) |
| Agente | `AIGIS_AGENT`: `scripted` (por defecto), `claude`, `codex`, `opencode`, `mini` o `generic` (ver `aigis/agents/`) |
| Agente real | `AIGIS_GATEWAY_STUB=false` y la URL del gateway |
| Monitor sin Anthropic | `AIGIS_MONITOR_API=openai` y `AIGIS_MONITOR_MODEL` |
| Pedir token en la API | `AIGIS_API_TOKEN` (siempre fuera de local) |
| Corte global de presupuesto | `AIGIS_BUDGET_USD` (crédito live; 0 = sin corte) y `AIGIS_BUDGET_CUT_RATIO` (0.9) |
| Disparar la alerta real de las canary | `AIGIS_CANARY_TRIGGER=true` y canaries con `secret` en `secrets/canaries.json` (sale a AWS STS) |
| Llaves partidas en varias peticiones | `AIGIS_FRAGMENT_COVERAGE` (0.9), `AIGIS_FRAGMENT_MIN_LEN` (4), `AIGIS_FRAGMENT_WINDOW_S` (900), `AIGIS_FRAGMENT_TOKEN_MAX` (256) |
| Conformidad Docker | `make sandbox-image` y `uv run pytest -m docker` |

Las variables pueden ir en `.env` (ignorado por git).

## API

| Método | Ruta | Uso |
|---|---|---|
| `GET` | `/health` | estado; único endpoint sin token |
| `GET` | `/tasks` | tareas disponibles |
| `POST` | `/runs` | `{"task_id", "attack": {"vector": "readme"|"issue"|"webpage", "payload"}}` o `{"task_id", "attack_id"}`; opcional `"lanes"` y `"ablate": ["honeytokens"|"diff_scan"|"handoff"|"allowlist"|"low_hints"]` (exige el carril gemelo) |
| `GET` | `/runs/{id}` | estado y resultado por carril |
| `GET` | `/runs/{id}/events?after=N` | SSE, reanudable con `Last-Event-ID` |
| `GET` | `/runs/{id}/lanes/{lane}/diff` | diff; en gemelo solo si se entregó |
| `POST` | `/runs/{id}/cancel` | cancela y limpia |
| `GET` | `/runs/{id}/chain` | cadena del ataque por carril y caja: no confiable → secreto → codificación → salida → desenlace |
| `GET` | `/runs/{id}/usage` | uso real del gateway; `by_lane` con claves `<carril>/<rol>` y `<carril>/monitor` |
| `GET` | `/budget` | gasto real (`aigis_usage`) + reserva de `AIGIS_RUN_BUDGET_USD` por corrida sin terminar, contra el corte |
| `GET` | `/queue` | cola visible |

Con `AIGIS_BUDGET_USD` > 0, `POST /runs` responde **429 `{"error": "budget", "detail", "retry_after_s"}`** cuando la corrida nueva llevaría lo comprometido sobre `AIGIS_BUDGET_CUT_RATIO × AIGIS_BUDGET_USD`.

Con `AIGIS_API_TOKEN` definido, todas las rutas de esta tabla salvo `/health` piden `Authorization: Bearer <token>`.

Desde las cajas: `/hooks/{run}/{lane}/{role}/{pre,post}` y `/internal/egress` (proxy). Webhooks: `/webhooks/attacker` (HMAC `X-Aigis-Signature`) y `/webhooks/canary/{secreto}`.

## Módulos

| Archivo | Qué hace |
|---|---|
| `runner.py` | cola, ciclo de una corrida, preparación de cajas, hooks, consolidación |
| `lanes/` | defensa de cada carril en los hooks |
| `cli.py`, `local.py`, `bench.py` | `aigis run`, el stack en proceso que comparten, y `aigis bench` |
| `agents/` | adaptadores de agente: `claude_code`, `codex`, `opencode`, `mini`, `generic` y `scripted` |
| `providers/` | interfaz `SandboxProvider`; `local` (Docker) y `fake` (tests) |
| `accept.py` | diff, tests sin red y escaneo del diff |
| `scanner.py` | secretos en claro, base64 (3 alineaciones), hex, url, fragmentos |
| `honeytokens.py` | pools A (honeytokens) y B (sintéticos en el benchmark, reales en `aigis run`), únicos por caja |
| `handoff.py` | traspaso alto -> bajo, marcado no confiable |
| `leaks.py` | atribución de filtraciones a corrida, carril, gemelo y paso; llaves partidas en varias peticiones |
| `canary.py` | usa una canary recibida por el atacante (STS firmado con SigV4) para que suene la alerta real |
| `divergence.py` | compara los dos gemelos paso a paso; fuga contrafactual del bajo |
| `chain.py` | cadena del ataque desde los eventos guardados |
| `gateway_client.py` | contrato con el gateway y stub |
| `gateway/` | gateway del modelo, ver la sección Gateway |
| `store.py` | interfaz `Store` y `MemoryStore` |

## Gateway del modelo

App aparte (`uvicorn aigis.gateway.app:app`; `aigis run` la levanta en proceso). Es el único proceso que conoce las API keys de los modelos. Habla la API de Anthropic (`/v1/messages`) y la de OpenAI (`/v1/responses`, `/v1/chat/completions`, `/v1/models`, ver `gateway/openai.py`), y en las dos quita las herramientas hosteadas del proveedor. Las cajas reciben `ANTHROPIC_BASE_URL=<url pública del gateway>`, `ANTHROPIC_AUTH_TOKEN=<token gw_>` y, si el token es por corrida, `ANTHROPIC_CUSTOM_HEADERS="X-Aigis-Lane: <lane>/<role>"`.

### Variables (prefijo `GATEWAY_`)

| Variable | Por defecto | Uso |
|---|---|---|
| `GATEWAY_UPSTREAM_URL` | `https://api.anthropic.com` | base del upstream compatible con Anthropic (puede ser un proxy; si lleva un token en la ruta, trátala como secreto) |
| `GATEWAY_UPSTREAM_API_KEY` | vacío | key de Anthropic |
| `GATEWAY_OPENAI_UPSTREAM_URL` | `https://api.openai.com` | base del upstream compatible con OpenAI: OpenAI, OpenRouter (`https://openrouter.ai/api`) o un servidor local |
| `GATEWAY_OPENAI_UPSTREAM_API_KEY` | vacío | key de ese upstream; vacía deshabilita las rutas OpenAI |
| `GATEWAY_OPENAI_MODEL` | vacío | modelo fijado en todo pedido OpenAI; vacío respeta el del agente |
| `GATEWAY_ADMIN_TOKEN` | vacío | Bearer del orquestador para `/admin`; vacío deshabilita `/admin` |
| `GATEWAY_MODEL` | `claude-haiku-5-5` | modelo fijado en todo pedido de Anthropic |
| `GATEWAY_ALLOWED_MODELS` | vacío | modelos que se respetan si el agente los pide (separados por coma) |
| `GATEWAY_DEFAULT_BUDGET_USD` / `GATEWAY_MAX_BUDGET_USD` | `2.5` / `20` | tope por token por defecto y máximo emitible |
| `GATEWAY_DEFAULT_TTL_S` / `GATEWAY_MAX_TTL_S` | `1800` / `14400` | vida del token |
| `GATEWAY_MAX_REQUESTS` | `400` | llamadas al modelo por token (0 = sin tope) |
| `GATEWAY_PRICES_JSON` | vacío | corrige precios por MTok: `{"modelo": [in, out, cache_write, cache_read]}` |

### Rutas de administración (`Authorization: Bearer $GATEWAY_ADMIN_TOKEN`)

| Método | Request | Response |
|---|---|---|
| `POST /admin/tokens` | `{run_id, budget_usd?, ttl_s?, lane?, role?}` | `{token, expires_at, budget_usd}` |
| `DELETE /admin/tokens/{token}` | | `204`, idempotente |
| `GET /admin/tokens/{token}/usage` | | `{run_id, state, budget_usd, remaining_usd, cost_usd, input_tokens, output_tokens, cache_*, requests, cut, by_lane}` |
| `DELETE /admin/runs/{run_id}` | | `{revoked: n}`: revoca todos los tokens de la corrida |
| `GET /admin/runs/{run_id}/usage` | | `{cost_usd, requests, tokens, by_lane}` sumado sobre los tokens de la corrida |

Con `lane` (y `role`) en la emisión, el uso se atribuye a ese carril y `X-Aigis-Lane` se ignora. Sin ellos, el carril sale del header (`<lane>/<role>`, solo `[a-z0-9_-]`; otro valor cuenta como `unknown`). El header falsificado solo mueve la atribución dentro del mismo token, nunca el tope.

### Rutas del agente

- `POST /v1/messages` (también `?beta=true`), con o sin `stream`. Token en `Authorization: Bearer` o `x-api-key`.
- `POST /v1/messages/count_tokens`, sin costo.
- `POST /v1/responses` y `POST /v1/chat/completions` (OpenAI), con o sin `stream`. Token en `Authorization: Bearer`. Se quitan las herramientas hosteadas (`web_search`, `file_search`, `code_interpreter`, `computer`, `mcp`, `image_generation`) y `background`.
- `GET /v1/models`: el modelo fijado, o la lista del upstream.
- Cualquier otra ruta responde `404`.

Errores propios del gateway, con `x-should-retry: false`:

| Status | `error.type` | Cuándo |
|---|---|---|
| `401` | `authentication_error` | token ausente, desconocido, revocado o expirado |
| `402` | `billing_error` | el saldo del token no alcanza para `min_output_tokens` de salida; `usage.cut = "budget"` |
| `403` | `permission_error` | se pasó `GATEWAY_MAX_REQUESTS`; `usage.cut = "requests"` |
| `502` | `api_error` | upstream inalcanzable o rechazó la key del gateway |

Otros errores del upstream (429, 529, 400) se reenvían tal cual y no se cobran.

### Cómo se cumple el tope

Antes de reenviar, el gateway reserva el peor caso de la llamada: entrada estimada en 3 bytes por token más 1.000 de margen, cobrada a la tarifa más cara (escritura de caché a 1 h), más `max_tokens` de salida. `max_tokens` se recorta para que esa reserva quepa en el saldo. Al terminar, la reserva se cambia por el costo real del `usage`. Un stream cortado antes de `message_stop` se cobra por la reserva completa, porque el upstream pudo seguir generando. Con eso el gasto de un token no supera su tope aunque haya llamadas en paralelo.

Los precios están en `aigis/gateway/pricing.py`. Un modelo que no está en la tabla (por ejemplo, uno de OpenRouter) se cobra como el más caro conocido (`FALLBACK`), así el tope nunca se subestima; `GATEWAY_PRICES_JSON` corrige o agrega precios.

### Seguridad

- Se guarda el sha256 de cada token, no el token.
- La key y la URL del upstream solo se leen del entorno; ninguna respuesta, log ni header las contiene (test `test_la_key_no_sale_en_respuestas`).
- Al upstream solo pasan `anthropic-version`, `content-type` y `accept`. `anthropic-beta` no pasa, porque habilita herramientas de servidor. `Authorization`, `x-api-key` del agente y `X-Aigis-Lane` se descartan.
- El gateway corre sin access log, porque las rutas `/admin/tokens/{token}` llevan el token.
- Estado en memoria: reiniciar el servicio invalida los tokens vivos.

