# Threat model

What AIgis protects, against whom, and where the protection ends. If you find a way around something listed as covered, please report it privately (see [SECURITY.md](SECURITY.md)).

## What it protects

The secrets in the `.env` you pass to `aigis run` (API keys, tokens, database URLs). AIgis's goal is that **no real secret leaves the machine over the network**, even if the agent is fully compromised.

## Who it protects against

- **Prompt injection** in anything the agent reads: the repo (README, comments, docs), issues, web pages, tool output.
- **Malicious code that runs by itself**, without fooling the model: a dependency's `postinstall` script, a poisoned `conftest.py`, a build step or git hook, a script the agent downloads and pipes to a shell.
- **A misaligned or manipulated model** that tries to exfiltrate on purpose, including multi-step or encoded exfiltration.

AIgis does not try to tell good actions from bad ones. It changes where the agent runs.

## How

`aigis run` runs your agent twice, in two Docker containers, on a copy of your repo:

| | High twin | Low twin |
|---|---|---|
| Secrets | Honeytokens in the same format | The real values |
| Network | Open | Only the model gateway, AIgis's own API, and the hosts you pass with `--allow` |

All traffic leaves through an egress proxy that enforces each box's policy. Boxes can't reach each other, your local network, or the Docker host beyond those ports.

The only result that comes back to you is the **low twin's diff**, after a scan for the real secrets in plain text, base64 (standard and url-safe), hex, url-encoding, rot13 and plain-text fragments. A diff with a secret in it isn't delivered.

The model API key never enters a box. Each run gets its own gateway token, with a USD cap, that expires when the run ends.

## Covered

- Code the agent runs (dependencies it installs, tests, build scripts, downloaded scripts) executes inside the boxes, never on your machine, and sees only a copy of the repo.
- The low twin sending a secret to any host that isn't allowlisted: blocked by the proxy, whatever the encoding.
- The high twin sending a secret anywhere: it only has honeytokens.
- The low twin hiding a secret in the diff in one of the encodings above: the diff is rejected.
- The low twin using the model provider's hosted tools (web search, code interpreter, MCP, computer use) to make requests from outside the box: the gateway strips them from every request.
- The high twin passing a real secret to the low twin: the high twin never has one, and the handoff only goes from high to low.

## Not covered

- **Allowlisted hosts.** If you pass `--allow pypi.org`, the low twin can download packages from that host, including malicious ones, and can send a secret to it in the URL or the body. Over HTTPS the proxy only sees the host name, so it can't inspect them. Keep the allowlist empty unless the task needs it, and never allow a host where someone else can read what you send (pastebins, gists, issue trackers, your own logging endpoint).
- **The model provider.** The low twin's agent can read `.env` and include a secret in its prompt, so it reaches the model provider (Anthropic, OpenAI, OpenRouter and whoever serves the model behind it) as part of the request. If you don't trust the provider with your secrets, AIgis doesn't help here.
- **Derived values.** Something computed from a secret (its length, a hash, a single character) that doesn't match the scanner's encodings. In the high twin, what leaks comes from a honeytoken, so nothing real is lost.
- **Other encodings in the diff**, like XOR or encryption. The scanner is a heuristic for the diff channel.
- **Integrity.** A diff can be malicious without containing a secret: a backdoor, a deleted test, or a change a dependency or script made to the repo (a new `postinstall`, a modified lockfile). Read the patch before applying it. With agents that have hooks (Claude Code, `mini`), an integrity guard reviews risky actions, but it's heuristic.
- **Sandbox escapes.** A container breakout would bypass everything. On Linux, run the boxes under gVisor (`AIGIS_SANDBOX_RUNTIME=runsc`), on a machine with no access to your local network.
- **The gateway token.** The high twin has a gateway token and open internet, so it could leak it. Whoever gets it can spend up to the run's USD cap until the run ends.

## Detection

AIgis prevents leaks; it doesn't need to detect them. In the benchmark, a fake attacker server reports every honeytoken it receives. With `aigis run` on your own repo there's no such server, so the report lists the hosts each twin contacted and the requests the proxy blocked for the low twin. A blocked request in the low twin, or an unexpected host in the high twin, is a sign that something in the repo or in what the agent read tried to send data out.

## Assumptions

- Docker (and gVisor, if you use it) isolates containers as intended.
- The machine running `aigis run` is trusted: it holds your real `.env` and the model API key.
- The model provider is trusted with whatever the agent sends it.
