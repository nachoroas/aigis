# Entorno de desarrollo

Qué instalar y cómo dejar el proyecto corriendo en local, igual para todo el equipo.

## 1. Herramientas

| Herramienta | Versión | Para qué | Instalación |
|---|---|---|---|
| Git | 2.4x+ | Control de versiones | https://git-scm.com |
| Docker Desktop | 28+ | Las cajas de los agentes | https://www.docker.com/products/docker-desktop |
| uv | 0.13+ | Python 3.12 y dependencias de la API | `pip install --user uv` o https://docs.astral.sh/uv |
| make | 4+ | Atajos del `Makefile` (opcional) | Windows: `winget install ezwinports.make` |

No hace falta instalar Python 3.12 a mano: `uv` lo descarga solo para el proyecto.

### Notas para Windows

- Si `uv` se instaló con `pip install --user`, agregar al `Path` de usuario la carpeta `%APPDATA%\Python\Python3XX\Scripts`. Revisar que la entrada no quede con espacios al inicio.
- Después de cambiar el `Path`, reiniciar la terminal (y el editor).
- Docker Desktop tiene que estar abierto para usar `docker` y correr los tests.
- El repo fuerza finales de línea LF (`.gitattributes`), porque los scripts se copian a contenedores Linux y con CRLF fallan (`bash\r: not found`). Si clonaste antes del commit que agregó `.gitattributes`, tu copia de trabajo puede seguir en CRLF. Con todo commiteado, corre una vez:

  ```bash
  git rm --cached -r . && git reset --hard
  ```

  Para revisar que no quede ningún archivo en CRLF: `git ls-files --eol | grep w/crlf` no debería mostrar nada.

## 2. Primer setup

```bash
git clone https://github.com/nachoroas/aigis.git
cd aigis

cd services/api && uv sync        # crea .venv con Python 3.12 y las dependencias
```

Las keys de modelo (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY` u `OPENROUTER_API_KEY`) van en el entorno de tu terminal. `aigis run` y `aigis bench` las leen de ahí y solo las conoce el gateway. `.env.example` es solo para levantar el orquestador y el gateway como servidores (`make api`, `make gateway`).

## 3. Comandos del día a día

| Qué | Con make | Sin make |
|---|---|---|
| Imágenes del sandbox | `make sandbox-image` | `docker build -t aigis-sandbox:local sandbox` y `docker build -t aigis-proxy:dev egress_proxy` |
| Tests | `make test` | `cd services/api && uv run pytest` |
| Tests de aislamiento | `make test-docker` | `cd services/api && uv run pytest -m docker` |
| Benchmark | `make bench` | `cd services/api && uv run aigis bench` |
| Tu agente sobre un repo | — | `cd services/api && uv run aigis run --repo <ruta> -- ...` |

`aigis run` y `aigis bench` construyen solos las imágenes que falten (la base, el proxy y las de Codex u OpenCode).

## 4. Flujo de trabajo

- Los cambios llegan a `main` por pull request.
- Las decisiones del proyecto están en [`docs/DECISIONES.md`](DECISIONES.md); lo que se escribió durante la hackatón, en [`docs/historia/`](historia/).
- Para agregar un agente, escribe un adaptador en `services/api/aigis/agents/` (ver `docs/image-contract.md` para su imagen).
