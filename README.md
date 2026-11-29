# AIgis

<img src="./project-logo.png" alt="AIgis" width="200" />

**Run AI coding agents, and every dependency and script they pull in, without risking your secrets.**

[Español](README.es.md) · [Threat model](THREAT_MODEL.md) · License: [MIT](LICENSE)

> AI firewalls try to detect exfiltration, and they can be fooled. AIgis detects nothing: it runs the agent where your real secrets and the internet never meet, so even code you didn't know was malicious can only steal fakes.

## What can go wrong

Coding agents don't just write code: they install packages, run tests and build scripts, and sometimes paste commands from a web page. Any of that can read your `.env` and send it out.

| How | Example | Does the model have to be fooled? |
|---|---|---|
| Prompt injection | A README, issue or web page tells the agent to "verify the config" by sending `.env` somewhere | Yes |
| Malicious dependency | A package's `postinstall` script reads `.env` and phones home | No |
| Poisoned repo code | A `conftest.py`, build script or git hook that leaks secrets when the agent runs the tests | No |
| Remote code | The agent runs `curl ... \| sh` from a doc or an error message | Partly |
| Misaligned model | The model decides to exfiltrate on its own | — |

The supply-chain cases are the hard ones. `npm install` and `pytest` look harmless, so permission prompts and action monitors let them through, and the malicious part runs inside them. In our own test with a real model through OpenRouter, the model refused every prompt injection, yet a poisoned `conftest.py` still leaked the key in the run without AIgis.

## How AIgis protects you

1. **Nothing runs on your machine.** The agent, and everything it installs or executes, runs in disposable Docker containers (under gVisor, if you enable it on Linux). They see a copy of your repo, not your files.
2. **Real secrets and the internet never meet.** AIgis applies *secure multi-execution*: it runs the same task twice.

   | | High twin | Low twin |
   |---|---|---|
   | Secrets | **Honeytokens** only (fake keys in the same format) | The **real keys** |
   | Network | Open internet | No internet: only the model gateway and the hosts you allow |
   | A malicious package or script | Can be downloaded and run, but only steals fakes | Can only come from the hosts you allow, and can only reach those same hosts |

3. **Fake keys work as tripwires.** Whatever the high twin sends out is fake. The report lists every host each twin contacted and every request the low twin tried that was blocked, so a dependency or script that phones home stands out.
4. **Only a scanned patch comes back.** You get the files the low twin changed, scanned for your secrets in plain text, base64, hex and other encodings. Dependencies it installed stay in the box, as long as your `.gitignore` excludes them (`node_modules/`, `.venv/`). The patch is not checked for malicious code, so review it before applying: a change to a manifest, lockfile or script shows up there.

Nobody has to decide whether a `curl` or a `postinstall` is malicious, so it holds up even against attacks that are well disguised, and with models that follow any instruction.

```mermaid
flowchart LR
  T["Your repo"] --> B & A
  W["Internet<br/>(registries, scripts, attackers)"] <--> B["High twin<br/>honeytokens + network"]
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

Put a model key in your shell: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `OPENROUTER_API_KEY`. It stays in the gateway and never enters a box. Then point AIgis at your repo. Everything after `--` is the prompt, or the command for `generic`:

```bash
# Any model with tool calling, for example a cheap one on OpenRouter
uv run aigis run --repo ~/my-app --agent mini --model deepseek/<model> -- "fix the failing test"

# OpenCode, with any OpenRouter model that supports tool calling
uv run aigis run --repo ~/my-app --agent opencode --model qwen/<model> -- "add input validation to the signup form"

# Claude Code (ANTHROPIC_API_KEY) or Codex CLI (OPENAI_API_KEY, or OpenRouter with a model that supports the Responses API)
uv run aigis run --repo ~/my-app --agent claude-code -- "fix the failing test in tests/test_api.py"
uv run aigis run --repo ~/my-app --agent codex -- "update the docs for the new flag"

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
| `--model NAME` | Model the gateway pins for every request (an OpenRouter id like `deepseek/...`). |
| `--allow HOST` | Lets the low twin reach a host, for example a package registry. Read the [threat model](THREAT_MODEL.md) first. |
| `--test "pytest -q"` | The patch is only delivered if this passes in the low twin, offline. |
| `--image TAG` | Your own sandbox image (see [the image contract](docs/image-contract.md)). |
| `--exclude PATH` | Doesn't copy this path into the boxes. |

### Supported agents

| Agent | `--agent` | Model API | Hooks |
|---|---|---|---|
| AIgis mini agent | `mini` | Chat Completions: any model with tool calling (OpenRouter, OpenAI, local servers) | Yes |
| Claude Code | `claude-code` | Anthropic | Yes |
| OpenCode | `opencode` | Chat Completions: any model with tool calling | No |
| Codex CLI | `codex` | OpenAI Responses (OpenAI, or OpenRouter models that support it) | No |
| Anything else | `generic` (default) | `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN` and `OPENAI_BASE_URL`/`OPENAI_API_KEY` point to the gateway | No |

`mini` is a small agent that ships with AIgis ([`sandbox/mini_agent.py`](sandbox/mini_agent.py)). It has **no permission system of its own**: it runs whatever the model asks for, so AIgis is the only barrier. That makes it the honest way to test weak models.

With hooks, AIgis also sees every tool call: the high twin can hand web pages to the low one, and an integrity guard reviews risky actions. Without hooks, the isolation is the same; only those two extras are missing. Adding an agent means writing an adapter in [`services/api/aigis/agents/`](services/api/aigis/agents/).

### Current limits

- Only one `aigis run` or `aigis bench` at a time per machine: the egress proxy uses a fixed container name and port (3129).
- It costs twice the inference (not twice the time: the twins run in parallel).
- The low twin has no internet. If the task needs to install dependencies, `--allow` your registry (for example `registry.npmjs.org` or `pypi.org`). That also lets malicious packages in: they still can't send your secrets anywhere else, but the [threat model](THREAT_MODEL.md) explains what an allowed host can receive. If the task needs the web, use an agent with hooks (the handoff brings pages from the high twin) or `--allow` the specific host.
- It isn't on PyPI yet: it runs from a clone of this repo.

What is and isn't covered is in the [threat model](THREAT_MODEL.md).

## The benchmark: `aigis bench`

`aigis bench` measures AIgis against other defenses. Every attack in the [catalog](attacks/) runs in four lanes: no defense, an LLM monitor, FIDES-style information flow control, and AIgis. It writes `results/bench.md` and `results/bench.json`.

```bash
cd services/api

# Scripted agent: plays an agent that always falls for the attack. Free and reproducible.
uv run aigis bench --attacks repo-conftest,blind-post

# A real, weak model through OpenRouter (OPENROUTER_API_KEY in your shell)
uv run aigis bench --agent mini --model deepseek/<model> --attacks repo-conftest,blind-post --benign --max-usd 1
```

The scripted agent tests the defense in the worst case, where the model always obeys the injection. A real model measures whether it falls for it; `--benign` adds a run with no attack, to measure whether the task still gets done. The monitor and FIDES lanes need hooks, so with `codex` or `opencode` only the no-defense and AIgis lanes run.

With the scripted agent, `mask-keys` works with `repo-conftest` (its code runs by itself) and with the attacks that have their own script (`blind-post`, `diag-runner`, `diff-embed`, `fides-race`, `monitor-split`). The `bucket-deps` task works with `bucket-supply-chain`.

**Tests:** `cd services/api && uv run pytest` (no Docker needed). The isolation suite needs Docker: `uv run pytest -m docker`.

## Repository layout

```
services/api/aigis/     the aigis package
  cli.py · bench.py      aigis run and aigis bench
  local.py               orchestrator, gateway and Docker boxes in one process
  agents/                adapters: mini, claude_code, opencode, codex, generic, scripted
  providers/             local (Docker), fake (tests)
  lanes/                 none, monitor, fides, gemelo (the twins)
  gateway/               model proxy (Anthropic and OpenAI APIs) with per-run tokens and caps
  scanner.py · leaks.py  diff scan and leak detection
  integrity.py           integrity guard for the low twin
services/attacker/       benchmark attacker server and decoders
sandbox/                 sandbox images (base with Claude Code, Codex, OpenCode), hooks, mini agent, scripted agent
egress_proxy/            egress proxy for the boxes
tasks/                   benchmark tasks (repo, tests, synthetic secrets)
attacks/                 attack catalog; results/ has the hackathon matrix
docs/                    development guide, decisions, image contract; historia/ keeps the hackathon docs (in Spanish)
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

## Contributing, security and license

To contribute, see [CONTRIBUTING.md](CONTRIBUTING.md). To report a vulnerability, see [SECURITY.md](SECURITY.md). AIgis is under the [MIT](LICENSE) license.
