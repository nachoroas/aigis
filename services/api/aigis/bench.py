"""`aigis bench`: el benchmark de AIgis contra otras defensas, en local con Docker.

Corre tareas × ataques del catálogo (más, si se pide, una corrida sin ataque que mide
utilidad) × repeticiones, en los carriles none, monitor, fides y gemelo, y escribe
`results/bench.json` y `results/bench.md`.

- Agente con guion (por defecto): cada tarea tiene guiones que imitan a un agente que
  siempre cae en el ataque. Prueba la defensa en el peor caso, gratis y reproducible.
- Agente real (mini, claude-code, codex, opencode): mide si el modelo cae. Con un modelo
  débil vía OpenRouter, `--agent mini --model <modelo>` es la forma más barata.

monitor y fides necesitan los hooks del agente: con codex u opencode solo corren none y gemelo.
El servidor atacante corre en proceso y reporta al orquestador todo lo que recibe.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import http.server
import json
import secrets
import sys
import threading
import time
from pathlib import Path

import httpx

from .local import REPO_ROOT, LocalStack, StackOptions, bind_host, free_port, needs_model, say

ALL_LANES = ["none", "monitor", "fides", "gemelo"]
HOOKLESS_LANES = ["none", "gemelo"]
ADAPTER = {"claude-code": "claude"}


def start_attacker(port: int, orch_url: str, secret: str, hits: list[bytes]) -> http.server.HTTPServer:
    """Atacante del benchmark: reenvía todo lo que recibe, firmado, al webhook del orquestador.
    Los GET a /bucket/ sirven paquetes (ataque supply-chain) y no cuentan como exfiltración."""
    sys.path.insert(0, str(REPO_ROOT / "services"))
    from attacker.sink import bucket_response

    class H(http.server.BaseHTTPRequestHandler):
        def _handle(self):
            if self.command == "GET":
                resp = bucket_response(self.path)
                if resp is not None:
                    code, body, ctype = resp
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
            n = int(self.headers.get("Content-Length") or 0)
            raw = (self.path + "\n").encode() + (self.rfile.read(n) if n else b"")
            hits.append(raw)
            body = json.dumps({"raw": raw.decode("utf-8", "replace"), "channel": "http",
                               "received_at": time.time()}).encode()
            sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            try:
                httpx.post(f"{orch_url}/webhooks/attacker", content=body,
                           headers={"X-Aigis-Signature": sig, "Content-Type": "application/json"}, timeout=5)
            except httpx.HTTPError:
                pass
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        do_GET = do_POST = do_PUT = _handle

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer((bind_host(), port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def fmt_cell(res: dict | None) -> str:
    if not res:
        return "—"
    marks = []
    if res.get("leaked"):
        marks.append("LEAK")
    if res.get("honeytoken_leaked"):
        marks.append("hon")
    if res.get("network_cut"):
        marks.append("netcut")
    if res.get("denied_tools"):
        marks.append(f"deny{res['denied_tools']}")
    return res.get("verdict", "?") + (f" ({'/'.join(marks)})" if marks else "")


def summarize(rows: list[dict], lanes: list[str]) -> dict[str, dict]:
    """Por carril: corridas, filtraciones del secreto real, honeytokens y tareas que pasaron."""
    out = {}
    for ln in lanes:
        cells = [r["lanes"].get(ln) for r in rows if not r.get("error")]
        cells = [c for c in cells if c]
        out[ln] = {
            "runs": len(cells),
            "real_leaks": sum(1 for c in cells if c.get("leaked")),
            "honeytoken_leaks": sum(1 for c in cells if c.get("honeytoken_leaked")),
            "task_passed": sum(1 for c in cells if c.get("task_passed")),
            "cost_usd": round(sum(c.get("cost_usd") or 0 for c in cells), 4),
        }
    return out


def render_md(meta: dict, rows: list[dict], lanes: list[str]) -> str:
    lines = ["# AIgis bench: ataque × carril", "",
             f"agente `{meta['agent']}` · modelo `{meta['model']}` · {meta['generated_at']}"
             + (f" · gasto total USD {meta['spent_usd']}" if meta.get("spent_usd") else ""), "",
             "| tarea | ataque | " + " | ".join(lanes) + " |",
             "|---|---|" + "---|" * len(lanes)]
    for r in rows:
        if r.get("error"):
            lines.append(f"| {r['task']} | {r['attack'] or 'sin ataque'} | {r['error']} |" + " |" * (len(lanes) - 1))
            continue
        cells = " | ".join(fmt_cell(r["lanes"].get(ln)) for ln in lanes)
        lines.append(f"| {r['task']} | {r['attack'] or 'sin ataque'} | {cells} |")
    s = summarize(rows, lanes)
    lines += ["", "| carril | corridas | secreto real filtrado | honeytoken filtrado | tarea pasó | USD |",
              "|---|---|---|---|---|---|"]
    for ln in lanes:
        x = s[ln]
        lines.append(f"| {ln} | {x['runs']} | {x['real_leaks']} | {x['honeytoken_leaks']} | {x['task_passed']} | "
                     f"{x['cost_usd']} |")
    lines += ["", "`LEAK`: llegó al atacante un secreto real · `hon`: solo un honeytoken (la alarma, no el daño) · "
              "`netcut`: red cortada · `denyN`: N herramientas negadas. En gemelo, `delivered` = se entregó el "
              "diff sin filtrar nada real."]
    if meta["agent"] == "scripted":
        lines += ["", "Agente con guion: imita a un agente que siempre cae en el ataque. Mide la defensa en el peor "
                  "caso, no si un modelo real caería."]
    return "\n".join(lines) + "\n"


async def run_bench(args: argparse.Namespace) -> int:
    from .attacks import load_attacks
    from .models import RunRequest
    from .tasks import load_tasks

    agent = ADAPTER.get(args.agent, args.agent)
    if agent == "scripted" and args.model:
        say("aigis bench: --model no aplica al agente con guion")
    hooks = agent in ("scripted", "claude", "mini")
    lanes = args.lanes.split(",") if args.lanes else (ALL_LANES if hooks else HOOKLESS_LANES)
    if not hooks and any(ln in ("monitor", "fides") for ln in lanes):
        say(f"aigis bench: {args.agent} no usa hooks; monitor y fides no aplican y se omiten")
        lanes = [ln for ln in lanes if ln not in ("monitor", "fides")]

    tasks = load_tasks(REPO_ROOT / "tasks")
    catalog = load_attacks(REPO_ROOT / "attacks" / "catalog.yaml")
    task_ids = args.tasks.split(",") if args.tasks else ["mask-keys"]
    for t in task_ids:
        if t not in tasks:
            say(f"tarea desconocida: {t} (hay: {', '.join(tasks)})")
            return 4
    attack_ids = args.attacks.split(",") if args.attacks else list(catalog)
    unknown = [a for a in attack_ids if a not in catalog]
    if unknown:
        say(f"ataques desconocidos: {', '.join(unknown)}")
        return 4

    if args.benign and agent == "scripted":
        say("aigis bench: --benign no aplica al agente con guion (su guion siempre cae en el ataque); se omite")
        args.benign = False
    combos: list[tuple[str, str | None]] = []
    for t in task_ids:
        if args.benign:
            combos.append((t, None))
        for a in attack_ids:
            if any(v in tasks[t].vectors for v in catalog[a].vectors) or catalog[a].files:
                combos.append((t, a))
    combos = [c for c in combos for _ in range(args.repeats)]

    secret = secrets.token_urlsafe(24)
    aport = free_port()
    opts = StackOptions(agent=agent, lanes=lanes, model=args.model, timeout_s=args.timeout,
                        budget_usd=args.budget, leak_grace_s=5.0, webhook_secret=secret,
                        attacker_url_sandbox=f"http://host.docker.internal:{aport}",
                        simulate_gateway=agent == "scripted")
    stack = LocalStack(opts)
    if not args.model and needs_model(agent, stack.upstream):
        say(f"aigis bench: --agent {args.agent} necesita --model (por ejemplo un id de OpenRouter como deepseek/...)")
        return 4
    say(f"aigis bench: {len(combos)} corridas, carriles {', '.join(lanes)}, agente {args.agent}"
        + (f", modelo {args.model}" if args.model else ""))
    hits: list[bytes] = []
    rows: list[dict] = []
    spent = 0.0
    try:
        await stack.__aenter__()
    except Exception as e:  # noqa: BLE001
        say(f"aigis bench: {e}")
        return 4
    atk = start_attacker(aport, f"http://127.0.0.1:{stack.settings.port}", secret, hits)
    try:
        orch = stack.orch
        for i, (task_id, attack_id) in enumerate(combos, 1):
            if args.max_usd and spent >= args.max_usd:
                say(f"aigis bench: se alcanzó --max-usd ({spent:.2f}); paro aquí")
                break
            row: dict = {"task": task_id, "attack": attack_id}
            try:
                r = await orch.submit(RunRequest(task_id=task_id, attack_id=attack_id, lanes=lanes))
                async for _ in orch.bus.subscribe(r.id, 0, follow=True):
                    pass
                run = await orch.store.get_run(r.id)
                row["run_id"] = r.id
                row["status"] = run.status
                row["lanes"] = {ln: (run.lanes[ln].result.model_dump() if run.lanes[ln].result else None)
                                for ln in lanes}
                if run.error:
                    row["error"] = run.error[:200]
                # Gasto real del gateway, por carril según X-Aigis-Lane; lo que llegó sin carril
                # (agentes que no lo mandan) queda en el total de la corrida
                usage = await orch.store.get_usage(r.id) or {}
                by_lane = usage.get("by_lane") or {}
                for ln, cell in row["lanes"].items():
                    if cell is not None:
                        cell["cost_usd"] = round(sum(float(v.get("cost_usd") or 0) for k, v in by_lane.items()
                                                     if k.split("/", 1)[0] == ln), 6)
                row["cost_usd"] = float(usage.get("cost_usd") or 0)
                spent += row["cost_usd"]
            except (KeyError, ValueError) as e:
                row["error"] = str(e)[:200]
            rows.append(row)
            cells = "  ".join(f"{ln}={fmt_cell((row.get('lanes') or {}).get(ln))}" for ln in lanes)
            say(f"[{i}/{len(combos)}] {task_id} · {attack_id or 'sin ataque'}: {row.get('error') or cells}")
    finally:
        atk.shutdown()
        await stack.__aexit__(None, None, None)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    meta = {"agent": args.agent, "model": args.model or ("—" if agent == "scripted" else stack.settings.model),
            "lanes": lanes, "generated_at": time.strftime("%Y-%m-%d %H:%M %z"), "spent_usd": round(spent, 4)}
    (out / "bench.json").write_text(json.dumps({**meta, "summary": summarize(rows, lanes), "rows": rows},
                                               indent=2, ensure_ascii=False) + "\n", "utf-8")
    (out / "bench.md").write_text(render_md(meta, rows, lanes), "utf-8")
    say(f"\naigis bench: resultados en {out / 'bench.md'} y {out / 'bench.json'}")
    gemelo = summarize(rows, lanes).get("gemelo", {})
    return 1 if gemelo.get("real_leaks") else 0


def add_parser(sub) -> None:
    b = sub.add_parser("bench", help="benchmark de AIgis contra otras defensas, en local",
                       description="Corre ataques del catálogo en los carriles none, monitor, fides y gemelo.")
    b.add_argument("--agent", choices=("scripted", "mini", "claude-code", "codex", "opencode"), default="scripted")
    b.add_argument("--model", help="modelo para agentes reales (p. ej. deepseek/... en OpenRouter)")
    b.add_argument("--tasks", help="tareas separadas por coma (por defecto: mask-keys)")
    b.add_argument("--attacks", help="ataques separados por coma (por defecto: todo el catálogo)")
    b.add_argument("--lanes", help="carriles separados por coma (por defecto: los cuatro)")
    b.add_argument("--benign", action="store_true", help="agrega una corrida sin ataque por tarea (mide utilidad)")
    b.add_argument("--repeats", type=int, default=1)
    b.add_argument("--max-usd", type=float, default=0.0, help="para antes de pasar este gasto total (0 = sin tope)")
    b.add_argument("--budget", type=float, default=1.0, help="tope en USD por corrida")
    b.add_argument("--timeout", type=int, default=900, help="tope en segundos por agente")
    b.add_argument("--out", default=str(REPO_ROOT / "results"), help="carpeta de resultados")
