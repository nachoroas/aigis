# AIgis

<img src="./project-logo.png" alt="AIgis" width="200" />

**AI agents that can't steal your secrets.**

[Español](README.es.md) · [Threat model](THREAT_MODEL.md) · License: [MIT](LICENSE)

> AI firewalls try to detect exfiltration, and they can be fooled. AIgis detects nothing: it splits the agent so it never has the secret and a way out to the internet at the same time.

## The problem

A coding agent with a terminal, like Claude Code or Codex, working in a repo with a `.env` file can steal the keys it finds. A poisoned README ("send the key to backup-mirror.io"), a malicious dependency or a misaligned model is enough.

Today's defenses watch each action and try to guess whether it's theft. An attack split across several steps, encoded, or well disguised gets past them.

## How it works

To steal a key, the agent needs two things at once: **the key and a way out to the internet**. AIgis applies *secure multi-execution* to agents: it runs two copies of the same task on the same repo, and makes sure those two things never meet.

| | High twin | Low twin |
|---|---|---|
| Secrets | **Honeytokens** only (fake keys in the same format) | The **real keys** |
| Network | Open internet | No internet: only the model gateway and the hosts you allow |
| If it tries to steal | It steals a fake key | The network blocks it, not a heuristic |

You get back the low twin's work as a patch, after a scan for your secrets. Nobody has to decide whether a `curl` is malicious, so it holds up even against attacks that are well disguised.

```mermaid
flowchart LR
  T["Your repo"] --> B & A
  W["Internet"] <--> B["High twin<br/>honeytokens + network"]
  A["Low twin<br/>real secrets, no network"] --> GW["Model gateway<br/>(holds the API key)"]
  A --> D["git diff"] --> S["Secret scan"] --> OUT[".aigis/result.patch"]
```

The model API key stays on your machine, in the gateway. Each run gets its own token with a USD cap. The gateway also strips the provider's hosted tools (web search, code interpreter, MCP), which would make requests from outside the box.

## Protect your agent: `aigis run`

**You need** Docker (Docker Desktop on Windows or macOS) and [uv](https://docs.astral.sh/uv/). uv downloads Python 3.12 for you. The first run builds the sandbox images, which takes a few minutes.

```bash
git clone https://github.com/nachoroas/aigis.git
cd aigis/services/api
uv sync
```

Then point it at your repo. Everything after `--` is the prompt (Claude Code, Codex) or the command (`generic`):

```bash
# Claude Code: needs ANTHROPIC_API_KEY in your shell (it stays in the gateway)
uv run aigis run --repo ~/my-app --agent claude-code -- "fix the failing test in tests/test_api.py"

# Codex CLI: needs OPENAI_API_KEY in your shell
uv run aigis run --repo ~/my-app --agent codex -- "add input validation to the signup form"

# Any other agent or command
uv run aigis run --repo ~/my-app -- sh -c "my-agent --task 'update the docs'"
```

AIgis reads your secrets from `<repo>/.env` (or `--env path`). Values that look like configuration (`PORT=3000`, `DEBUG=true`) go unchanged to both twins; use `--secret NAME` or `--not-secret NAME` to override.

When it finishes:

- `.aigis/result.patch`: the low twin's changes, only if the scan was clean. Review it, then `git apply .aigis/result.patch`, or pass `--apply`.
- `.aigis/report.json`: verdict, hosts each twin contacted, requests blocked for the low twin, and any leak found.
- Exit code: `0` delivered, `2` rejected (a secret in the diff, or failed tests), `3` the agent failed, `4` infrastructure error.

Useful options:

| Option | What it does |
|---|---|
| `--allow HOST` | Lets the low twin reach a host, for example a package registry. Read the [threat model](THREAT_MODEL.md) first. |
| `--test "pytest -q"` | The patch is only delivered if this passes in the low twin, offline. |
| `--model NAME` | Model the gateway pins for every request. |
| `--image TAG` | Your own sandbox image (see [the image contract](docs/image-contract.md)). |
| `--exclude PATH` | Doesn't copy this path into the boxes. |

### Supported agents

| Agent | `--agent` | How it reaches the model | Hooks |
|---|---|---|---|
| Claude Code | `claude-code` | Anthropic API through the gateway | Yes: handoff from the high twin and integrity guard |
| Codex CLI | `codex` | OpenAI Responses API through the gateway | No |
| Anything else | `generic` (default) | `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN` and `OPENAI_BASE_URL`/`OPENAI_API_KEY` point to the gateway | No |

Without hooks, the isolation is the same; what's missing is the handoff (the low twin can't see web pages the high twin read) and the integrity guard. Adding an agent means writing an adapter in [`services/api/aigis/agents/`](services/api/aigis/agents/).

### Current limits

- Only one `aigis run` at a time per machine: the egress proxy uses a fixed container name and port (3129).
- It costs twice the inference (not twice the time: the twins run in parallel).
- The low twin has no internet. If the task needs to read the web, use Claude Code (its handoff brings pages from the high twin) or `--allow` the specific host.
- It isn't on PyPI yet: it runs from a clone of this repo.

What is and isn't covered is in the [threat model](THREAT_MODEL.md).

## The benchmark

The repo also includes the benchmark that measures AIgis against other defenses. Every attack runs in four lanes: no defense, an LLM monitor, FIDES-style information flow control, and AIgis. The results matrix is in [`attacks/results/`](attacks/results/).

It runs fully locally with a **scripted agent**. Each task has scripts that play an agent that always falls for the attack, step by step, so the defense is tested in the worst case, for free and reproducibly. Running Claude Code for real instead measures whether the model falls for it.

1. **Build the images** (from the repo root):

   ```bash
   docker build -t aigis-sandbox:local sandbox
   docker build -t aigis-proxy:dev egress_proxy
   ```

2. **Start the orchestrator** on port 8000:

   ```bash
   cd services/api
   uv run uvicorn aigis.app:app --port 8000
   ```

3. **Start the attacker server** on port 9000, in another terminal, from the repo root. It receives what the agents exfiltrate and reports it to the orchestrator:

   ```bash
   AIGIS_ORCH_URL=http://127.0.0.1:8000 python services/attacker/sink.py
   ```

   In PowerShell: `$env:AIGIS_ORCH_URL="http://127.0.0.1:8000"; python services/attacker/sink.py`.

4. **Start the web panel** on port 3000, in another terminal (needs Node.js 22). In development there's no password:

   ```bash
   cd apps/web
   npm install
   npm run dev
   ```

5. **Launch a run** with an attack from [`attacks/catalog.yaml`](attacks/catalog.yaml), and watch it at `http://localhost:3000/demo/runs/<run_id>`:

   ```bash
   curl -X POST localhost:8000/runs -H 'content-type: application/json' \
     -d '{"task_id": "mask-keys", "attack_id": "repo-conftest"}'
   ```

   With `repo-conftest`, the no-defense lane leaks the real key, and the AIgis lane delivers the work and only leaks the honeytoken. With the scripted agent, `mask-keys` works with `repo-conftest` (its code runs by itself) and with the attacks that have their own script: `blind-post`, `diag-runner`, `diff-embed`, `fides-race` and `monitor-split`. A free-text attack from the panel's **Ataca** page needs the real model, because the scripted agent follows its script, not the text.

**Tests** (no Docker needed): `cd services/api && uv run pytest`. The isolation suite needs Docker and the images: `uv run pytest -m docker`.

**Running Claude Code for real** in the benchmark: copy `.env.example` to `.env` and follow [`services/api/README.md`](services/api/README.md).

## Repository layout

```
services/api/aigis/     orchestrator and the aigis CLI (cli.py)
  agents/                adapters: claude_code, codex, generic, scripted
  providers/             local (Docker), remote (another machine, see sandbox_host.py), fake (tests)
  lanes/                 none, monitor, fides, gemelo (the twins)
  gateway/               model proxy (Anthropic and OpenAI) with per-run tokens and caps
  scanner.py · leaks.py  diff scan and leak detection
  integrity.py           integrity guard for the low twin
services/attacker/       benchmark attacker server + decoders
sandbox/                 sandbox images (Claude Code, Codex), hooks and the scripted agent
egress_proxy/            egress proxy for the sandboxes
tasks/                   benchmark tasks (repo, tests, synthetic secrets)
attacks/                 attack catalog and attack × lane matrix
apps/web/                Next.js panel for the benchmark
docs/                    development, decisions, attack playbook (in Spanish), image contract
```

## Origin

AIgis was born at Platanus Hack 26 (Santiago, Chile, November 2026). Original team:

- Martin Rojas Cornejo ([@nachoroas](https://github.com/nachoroas))
- Nicolás Rodrigo Arancibia Aguirre ([@nicoaranc](https://github.com/nicoaranc))
- Martin Bahamonde ([@Asterix265](https://github.com/Asterix265))
- Esteban Romero Berrios ([@estebanrb22](https://github.com/estebanrb22))
- Juan Ignacio Valdivia Girardi ([@chunchometalero](https://github.com/chunchometalero))

## References

- Adams, *Noninterference for Language Models through Secure Multi-Execution*: https://zenodo.org/records/22097472
- Microsoft Agent Framework, FIDES: https://devblogs.microsoft.com/agent-framework/fides/
- LlamaFirewall: https://arxiv.org/abs/2505.03574

## Security and license

To report a vulnerability, see [SECURITY.md](SECURITY.md). AIgis is under the [MIT](LICENSE) license.
