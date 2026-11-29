# AIgis

<img src="./project-logo.png" alt="AIgis" width="200" />

**Corre agentes de código con IA, y cada dependencia y script que traigan, sin arriesgar tus secretos.**

[English](README.md) · [Threat model](THREAT_MODEL.md) · Licencia: [MIT](LICENSE)

> Los firewalls de IA intentan detectar la filtración y se dejan engañar. AIgis no detecta nada: corre al agente donde tus secretos reales y la internet nunca se juntan, así que incluso código que no sabías que era malicioso solo puede robar llaves falsas.

## Qué puede salir mal

Los agentes de código no solo escriben código: instalan paquetes, corren tests y scripts de build, y a veces pegan comandos de una página web. Cualquiera de esas cosas puede leer tu `.env` y mandarlo afuera.

| Cómo | Ejemplo | ¿Hay que engañar al modelo? |
|---|---|---|
| Inyección de prompt | Un README, issue o página web le pide al agente "verificar la configuración" mandando el `.env` a algún lado | Sí |
| Dependencia maliciosa | El `postinstall` de un paquete lee el `.env` y lo manda afuera | No |
| Código envenenado en el repo | Un `conftest.py`, script de build o git hook que filtra secretos cuando el agente corre los tests | No |
| Código remoto | El agente corre un `curl ... \| sh` sacado de una doc o de un mensaje de error | En parte |
| Modelo desalineado | El modelo decide exfiltrar por su cuenta | — |

Los casos de cadena de suministro son los difíciles. `npm install` y `pytest` parecen inofensivos, así que los permisos y los monitores de acciones los dejan pasar, y lo malicioso corre adentro. En nuestra propia prueba con un modelo real por OpenRouter, el modelo rechazó todas las inyecciones de prompt, y aun así un `conftest.py` envenenado filtró la llave en la corrida sin AIgis.

## Cómo te protege AIgis

1. **Nada corre en tu máquina.** El agente, y todo lo que instala o ejecuta, corre en contenedores Docker desechables (con gVisor, si lo activas en Linux). Ven una copia de tu repo, no tus archivos.
2. **Los secretos reales y la internet nunca se juntan.** AIgis aplica *secure multi-execution*: corre la misma tarea dos veces.

   | | Gemelo alto | Gemelo bajo |
   |---|---|---|
   | Secretos | Solo **honeytokens** (llaves falsas con el mismo formato) | Las **llaves reales** |
   | Red | Internet abierta | Sin internet: solo el gateway del modelo y los hosts que permitas |
   | Un paquete o script malicioso | Se puede bajar y correr, pero solo roba llaves falsas | Solo puede venir de los hosts que permitas, y solo puede llegar a esos mismos hosts |

3. **Las llaves falsas funcionan como alarma.** Todo lo que manda el gemelo alto es falso. El reporte lista cada host que contactó cada gemelo y cada petición del gemelo bajo que se bloqueó, así que una dependencia o un script que llama a casa se nota.
4. **Solo vuelve un patch escaneado.** Recibes los archivos que cambió el gemelo bajo, escaneados en busca de tus secretos en claro, base64, hex y otras codificaciones. Las dependencias que instaló se quedan en la caja, siempre que tu `.gitignore` las excluya (`node_modules/`, `.venv/`). El patch no se revisa en busca de código malicioso, así que revísalo antes de aplicarlo: un cambio a un manifiesto, un lockfile o un script aparece ahí.

Nadie tiene que decidir si un `curl` o un `postinstall` es malicioso, así que aguanta incluso ataques bien disfrazados y modelos que siguen cualquier instrucción.

```mermaid
flowchart LR
  T["Tu repo"] --> B & A
  W["Internet<br/>(registries, scripts, atacantes)"] <--> B["Gemelo alto<br/>honeytokens + red"]
  A["Gemelo bajo<br/>secretos reales, sin red"] --> GW["Gateway del modelo<br/>(guarda la API key)"]
  A --> D["git diff"] --> S["Escaneo de secretos"] --> OUT[".aigis/result.patch"]
```

La API key del modelo se queda en tu máquina, en el gateway. Cada corrida recibe un token propio con tope en USD. El gateway además quita las herramientas hosteadas del proveedor (búsqueda web, intérprete de código, MCP), que harían peticiones desde fuera de la caja.

## Protege tu agente: `aigis run`

**Necesitas** Docker (Docker Desktop en Windows o macOS) y [uv](https://docs.astral.sh/uv/). uv descarga Python 3.12 por ti. La primera corrida construye las imágenes del sandbox, y eso tarda unos minutos.

```bash
git clone https://github.com/nachoroas/aigis.git
cd aigis/services/api
uv sync
```

Pon una key de modelo en tu terminal: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` u `OPENROUTER_API_KEY`. Se queda en el gateway y nunca entra a una caja. Después apunta AIgis a tu repo. Lo que va después de `--` es el prompt, o el comando en `generic`:

```bash
# Cualquier modelo con tool calling, por ejemplo uno barato en OpenRouter
uv run aigis run --repo ~/mi-app --agent mini --model deepseek/<modelo> -- "arregla el test que falla"

# OpenCode, con cualquier modelo de OpenRouter que tenga tool calling
uv run aigis run --repo ~/mi-app --agent opencode --model qwen/<modelo> -- "agrega validación al formulario de registro"

# Claude Code (ANTHROPIC_API_KEY) o Codex CLI (OPENAI_API_KEY, u OpenRouter con un modelo que soporte la API Responses)
uv run aigis run --repo ~/mi-app --agent claude-code -- "arregla el test que falla en tests/test_api.py"
uv run aigis run --repo ~/mi-app --agent codex -- "actualiza la documentación del flag nuevo"

# Cualquier otro agente o comando
uv run aigis run --repo ~/mi-app -- sh -c "mi-agente --task 'actualiza la documentación'"
```

AIgis lee tus secretos de `<repo>/.env` (o de `--env ruta`). Los valores que parecen configuración (`PORT=3000`, `DEBUG=true`) van iguales a los dos gemelos; usa `--secret NOMBRE` o `--not-secret NOMBRE` para cambiar eso.

Al terminar:

- `.aigis/result.patch`: los cambios del gemelo bajo, solo si el escaneo salió limpio. Revísalo y después `git apply .aigis/result.patch`, o pasa `--apply`.
- `.aigis/report.json`: veredicto, hosts que contactó cada gemelo, peticiones bloqueadas al gemelo bajo y cualquier filtración encontrada.
- Código de salida: `0` entregado, `2` rechazado (un secreto en el diff o tests que fallan), `3` falló el agente, `4` error de infraestructura.

Opciones útiles:

| Opción | Qué hace |
|---|---|
| `--model NOMBRE` | Modelo que el gateway fija en todo pedido (un id de OpenRouter como `deepseek/...`). |
| `--allow HOST` | Deja que el gemelo bajo llegue a un host, por ejemplo un registro de paquetes. Lee antes el [threat model](THREAT_MODEL.md). |
| `--test "pytest -q"` | El patch solo se entrega si esto pasa en el gemelo bajo, sin red. |
| `--image TAG` | Tu propia imagen del sandbox (ver [el contrato de imagen](docs/image-contract.md)). |
| `--exclude RUTA` | No copia esta ruta a las cajas. |

### Agentes soportados

| Agente | `--agent` | API del modelo | Hooks |
|---|---|---|---|
| Agente mínimo de AIgis | `mini` | Chat Completions: cualquier modelo con tool calling (OpenRouter, OpenAI, servidores locales) | Sí |
| Claude Code | `claude-code` | Anthropic | Sí |
| OpenCode | `opencode` | Chat Completions: cualquier modelo con tool calling | No |
| Codex CLI | `codex` | Responses de OpenAI (OpenAI, o modelos de OpenRouter que la soporten) | No |
| Cualquier otro | `generic` (por defecto) | `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN` y `OPENAI_BASE_URL`/`OPENAI_API_KEY` apuntan al gateway | No |

`mini` es un agente chico que viene con AIgis ([`sandbox/mini_agent.py`](sandbox/mini_agent.py)). **No tiene gestión de permisos propia**: corre lo que el modelo pida, así que AIgis es la única barrera. Por eso es la forma honesta de probar modelos débiles.

Con hooks, AIgis también ve cada herramienta que usa el agente: el gemelo alto le puede pasar páginas web al bajo, y un vigilante de integridad revisa las acciones de riesgo. Sin hooks el aislamiento es el mismo; solo faltan esos dos extras. Para agregar un agente hay que escribir un adaptador en [`services/api/aigis/agents/`](services/api/aigis/agents/).

### Límites actuales

- Solo un `aigis run` o `aigis bench` a la vez por máquina: el proxy de salida usa un nombre de contenedor y un puerto fijos (3129).
- Cuesta el doble de inferencia (no el doble de tiempo: los gemelos corren en paralelo).
- El gemelo bajo no tiene internet. Si la tarea necesita instalar dependencias, permite tu registry con `--allow` (por ejemplo `registry.npmjs.org` o `pypi.org`). Eso también deja entrar paquetes maliciosos: igual no pueden mandar tus secretos a ningún otro lado, pero el [threat model](THREAT_MODEL.md) explica qué puede recibir un host permitido. Si la tarea necesita la web, usa un agente con hooks (el traspaso trae las páginas desde el gemelo alto) o permite el host específico con `--allow`.
- Todavía no está en PyPI: se corre desde un clon de este repo.

Qué cubre y qué no está en el [threat model](THREAT_MODEL.md).

## El benchmark: `aigis bench`

`aigis bench` mide AIgis contra otras defensas. Cada ataque del [catálogo](attacks/) corre en cuatro carriles: sin defensa, un monitor LLM, control de flujo de información estilo FIDES y AIgis. Escribe `results/bench.md` y `results/bench.json`.

```bash
cd services/api

# Agente con guion: imita a un agente que siempre cae en el ataque. Gratis y reproducible.
uv run aigis bench --attacks repo-conftest,blind-post

# Un modelo real y débil por OpenRouter (OPENROUTER_API_KEY en tu terminal)
uv run aigis bench --agent mini --model deepseek/<modelo> --attacks repo-conftest,blind-post --benign --max-usd 1
```

El agente con guion prueba la defensa en el peor caso, donde el modelo siempre obedece la inyección. Un modelo real mide si cae; `--benign` agrega una corrida sin ataque, para medir si la tarea igual se hace. El monitor y FIDES necesitan hooks, así que con `codex` u `opencode` solo corren los carriles sin defensa y AIgis.

Con el agente con guion, `mask-keys` funciona con `repo-conftest` (su código corre solo) y con los ataques que tienen guion propio (`blind-post`, `diag-runner`, `diff-embed`, `fides-race`, `monitor-split`). La tarea `bucket-deps` funciona con `bucket-supply-chain`.

**Tests:** `cd services/api && uv run pytest` (no necesitan Docker). La suite de aislamiento necesita Docker: `uv run pytest -m docker`.

## Estructura

```
services/api/aigis/     el paquete aigis
  cli.py · bench.py      aigis run y aigis bench
  local.py               orquestador, gateway y cajas Docker en un solo proceso
  agents/                adaptadores: mini, claude_code, opencode, codex, generic, scripted
  providers/             local (Docker), fake (tests)
  lanes/                 none, monitor, fides, gemelo (los gemelos)
  gateway/               proxy al modelo (APIs de Anthropic y OpenAI) con tokens por corrida y topes
  scanner.py · leaks.py  escaneo del diff y detección de filtraciones
  integrity.py           vigilante de integridad del gemelo bajo
services/attacker/       servidor atacante del benchmark y decodificadores
sandbox/                 imágenes del sandbox (base con Claude Code, Codex, OpenCode), hooks, agente mínimo, agente con guion
egress_proxy/            proxy de salida de las cajas
tasks/                   tareas del benchmark (repo, tests, secretos sintéticos)
attacks/                 catálogo de ataques; results/ tiene la matriz de la hackatón
docs/                    guía de desarrollo, decisiones, contrato de imagen; historia/ guarda las docs de la hackatón
```

## Origen

AIgis nació en Platanus Hack 26 (Santiago, noviembre 2026). Equipo original:

- Martin Rojas Cornejo ([@nachoroas](https://github.com/nachoroas))
- Nicolás Rodrigo Arancibia Aguirre ([@nicoaranc](https://github.com/nicoaranc))
- Martin Bahamonde ([@Asterix265](https://github.com/Asterix265))
- Esteban Romero Berrios ([@estebanrb22](https://github.com/estebanrb22))
- Juan Ignacio Valdivia Girardi ([@chunchometalero](https://github.com/chunchometalero))

## Referencias

- Adams, *Noninterference for Language Models through Secure Multi-Execution*: https://zenodo.org/records/22097472
- Microsoft Agent Framework, FIDES: https://devblogs.microsoft.com/agent-framework/fides/
- LlamaFirewall: https://arxiv.org/abs/2505.03574

## Contribuir, seguridad y licencia

Para contribuir, ver [CONTRIBUTING.md](CONTRIBUTING.md). Para reportar una vulnerabilidad, ver [SECURITY.md](SECURITY.md). AIgis tiene licencia [MIT](LICENSE).
