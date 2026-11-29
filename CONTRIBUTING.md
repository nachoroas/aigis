# Contributing to AIgis

Thanks for helping. Issues and pull requests are welcome in English or Spanish.

**Security issues don't go in public issues.** If you found a way to get a real secret out of the low twin, or to escape a box, report it privately as described in [SECURITY.md](SECURITY.md).

## Setup

You need Docker and [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 for you.

```bash
git clone https://github.com/nachoroas/aigis.git
cd aigis/services/api
uv sync
```

More detail, including notes for Windows, in [`docs/DESARROLLO.md`](docs/DESARROLLO.md) (in Spanish).

## Tests

```bash
cd services/api
uv run pytest              # fast, no Docker
uv run pytest -m docker    # real isolation: builds the sandbox images if needed
uvx ruff check aigis tests --select F,E9
```

CI runs all three on every pull request, plus a gitleaks scan.

A change to the isolation (proxy, networks, secrets, the diff scan, the gateway) needs a test that would fail without it. If it fixes a hole, the test reproduces the attack.

## Where things live

- **A new agent:** an adapter in [`services/api/aigis/agents/`](services/api/aigis/agents/) (`command`, `env`, `files`, `on_line`, `has_hooks`), plus its image if it needs one ([image contract](docs/image-contract.md)). Look at `codex.py` or `opencode.py` for agents without hooks, and `mini.py` for one with hooks.
- **A new attack:** an entry in [`attacks/catalog.yaml`](attacks/catalog.yaml), with its files under `attacks/files/<id>/` if it injects code. Run it with `uv run aigis bench --attacks <id>`. See [`attacks/README.md`](attacks/README.md).
- **A new benchmark task:** a folder in [`tasks/`](tasks/) with `task.yaml`, `repo/`, `tests/` and `secrets.template`. See [`tasks/README.md`](tasks/README.md).
- **The model gateway:** [`services/api/aigis/gateway/`](services/api/aigis/gateway/). Anything that lets a box reach the outside through the provider (hosted tools, beta headers) must be stripped there.

## Ground rules

- Never put real credentials anywhere in the repo, including tests and tasks. Use made-up values in a real format.
- Keep [`THREAT_MODEL.md`](THREAT_MODEL.md) honest: if a change adds or removes a guarantee, update it in the same pull request.
- Code comments and internal docs are mostly in Spanish today. New code and docs can be in English.
