# Sandbox image contract

`aigis run --image <tag>` runs your agent in your own image. AIgis copies the repo, writes the secrets and talks to the agent through files and environment variables, so the image has to provide a few things.

## Required

- **A user named `agent`** with uid 1001. The agent runs as this user, never as root.
- **`/workspace`**, writable by `agent`. The repo is copied there and the agent runs with it as the working directory.
- **`git`**. AIgis makes a base commit before the agent starts and takes the diff against it at the end.
- **`sh`** and the usual coreutils.
- **Your agent's binary on the `PATH`**, for example `claude` or `codex`, or whatever your `generic` command calls.
- **No credentials baked in.** Every secret and token arrives when the box is created.

## Needed only for agents with hooks

Claude Code and the `mini` agent call AIgis's hooks before and after each tool. For that, the image needs:

- `python3`.
- `/opt/aigis/hooks/hook.py`, copied from [`sandbox/hooks/hook.py`](../sandbox/hooks/hook.py).

Without hooks, the twins' isolation works the same, but there's no handoff from the high twin to the low one and no integrity guard.

## What AIgis sets in the box

| Variable | Value |
|---|---|
| `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN` | The model gateway and the run's token |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY` | The same gateway (`/v1`) and the same token |
| `HTTP_PROXY`, `HTTPS_PROXY` | The egress proxy. Requests that ignore it go nowhere. |
| `AIGIS_HOOK_URL`, `AIGIS_HOOK_TOKEN` | AIgis's hook API, for agents with hooks |

The secrets are written to `/workspace/.env` (mode 600) after the base commit, so they never enter the repo's history. They are not exported to the agent's environment: your app or your agent reads them from the file, as it would on your machine.

## Examples

The easiest way is to start from AIgis's base image, which already has all of the above:

```dockerfile
FROM aigis-sandbox:local
USER root
RUN npm install -g your-agent@1.2.3
USER agent
```

[`sandbox/codex.Dockerfile`](../sandbox/codex.Dockerfile) and [`sandbox/opencode.Dockerfile`](../sandbox/opencode.Dockerfile) are the ones AIgis uses for Codex CLI and OpenCode. The `mini` agent needs no image of its own: AIgis copies its script into the box.
