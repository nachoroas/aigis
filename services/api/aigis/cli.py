"""`aigis run`: corre un agente sobre tu repo en los dos gemelos y entrega su trabajo como patch.

    aigis run --env .env -- <comando>                    # agente generic: cualquier comando
    aigis run --agent claude-code --env .env -- "arregla el test que falla"
    aigis run --agent codex --env .env -- "agrega validación al formulario"
    aigis run --agent mini --model deepseek/... -- "arregla el bug"   # con OPENROUTER_API_KEY

- Gemelo bajo: los secretos reales del `.env`, sin red salvo el gateway del modelo y `--allow`.
- Gemelo alto: honeytokens con el mismo formato, internet abierta.

Al terminar deja `.aigis/result.patch` (el diff escaneado del bajo) y `.aigis/report.json`.
Con `--apply` aplica el patch a tu working tree. Necesita Docker.

Códigos de salida: 0 entregado, 2 rechazado (secreto en el diff o tests), 3 falla del
agente, 4 error de infraestructura.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

from .local import LocalStack, StackOptions, needs_model, upstream_label
from .local import say as _say

EXIT_OK, EXIT_REJECTED, EXIT_AGENT, EXIT_INFRA = 0, 2, 3, 4
AGENTS = ("generic", "claude-code", "codex", "opencode", "mini")
# Nombre del adaptador (aigis/agents) para cada --agent
ADAPTER = {"claude-code": "claude"}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aigis", description="Corre tu agente sin que pueda robar tus secretos.")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="corre un agente sobre el repo en los dos gemelos",
                       description="Todo lo que va después de -- es el comando (generic) o el prompt "
                                   "(claude-code, codex).")
    r.add_argument("--repo", default=".", help="repo sobre el que trabaja el agente (por defecto, el actual)")
    r.add_argument("--env", dest="env_file", help="archivo con los secretos (por defecto, <repo>/.env si existe)")
    r.add_argument("--secret", action="append", default=[], metavar="NOMBRE",
                   help="trata esta variable como secreto aunque no lo parezca")
    r.add_argument("--not-secret", action="append", default=[], metavar="NOMBRE",
                   help="esta variable no es secreta: va igual a los dos gemelos")
    r.add_argument("--allow", action="append", default=[], metavar="HOST",
                   help="dominio al que el gemelo bajo puede salir (repetible)")
    r.add_argument("--agent", choices=AGENTS, default="generic",
                   help="mini: agente propio para cualquier modelo con tool calling (p. ej. vía OpenRouter)")
    r.add_argument("--image", help="imagen del sandbox con tu agente instalado (ver docs/image-contract.md)")
    r.add_argument("--model", help="modelo que fija el gateway para todo pedido (p. ej. deepseek/... en OpenRouter)")
    r.add_argument("--test", help="comando de tests que tiene que pasar en el gemelo bajo, p. ej. 'pytest -q'")
    r.add_argument("--exclude", action="append", default=[], metavar="RUTA", help="no copiar esta ruta a las cajas")
    r.add_argument("--out", default=".aigis", help="carpeta del patch y el reporte, relativa al repo")
    r.add_argument("--apply", action="store_true", help="aplica el patch a tu working tree si se entregó")
    r.add_argument("--timeout", type=int, default=1800, help="tope en segundos para el agente")
    r.add_argument("--budget", type=float, default=2.0, help="tope en USD de modelo para la corrida")
    r.add_argument("-q", "--quiet", action="store_true", help="no muestra el texto del agente")
    r.add_argument("args", nargs=argparse.REMAINDER, help="-- y el comando o el prompt")
    from .bench import add_parser

    add_parser(sub)
    return p


def split_env(env: dict[str, str], force: list[str], plain: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    from .honeytokens import is_secret

    secrets_, rest = {}, {}
    for k, v in env.items():
        if k in plain:
            rest[k] = v
        elif k in force or is_secret(k, v):
            secrets_[k] = v
        else:
            rest[k] = v
    return secrets_, rest


class Progress:
    """Resume los eventos de la corrida en la terminal, sin secretos (el bus ya redacta)."""

    def __init__(self, quiet: bool) -> None:
        self.quiet = quiet
        self.egress: dict[str, Counter] = {"alto": Counter(), "bajo": Counter()}
        self.denied: Counter = Counter()
        self.leaks: list[dict] = []

    def on(self, ev) -> None:
        d, role, t = ev.data, ev.role or "", ev.type
        tag = {"alto": "[alto]", "bajo": "[bajo]"}.get(role, "")
        if t == "agent.text" and not self.quiet:
            for line in str(d.get("text", "")).splitlines()[:20]:
                _say(f"{tag} {line[:300]}")
        elif t == "net.egress":
            host = f"{d.get('host')}:{d.get('port')}"
            if d.get("decision") == "deny":
                self.denied[host] += 1
                if role == "bajo":
                    _say(f"{tag} salida bloqueada: {host}")
            elif role in self.egress:
                self.egress[role][host] += 1
        elif t == "leak.detected":
            self.leaks.append({k: d.get(k) for k in ("pool", "source", "channel", "encoding", "env_name")} | {"role": role})
            what = "honeytoken" if d.get("pool") == "A" else "SECRETO REAL"
            _say(f"{tag} {what} {d.get('env_name') or ''} detectado ({d.get('source')}, {d.get('channel') or d.get('encoding')})")
        elif t == "lane.status" and role:
            _say(f"{tag} {d.get('status')}")
        elif t == "scan.result":
            _say(f"{tag} escaneo del diff: {'limpio' if d.get('clean') else 'SECRETO EN EL DIFF'}")
        elif t == "test.result":
            _say(f"{tag} tests: {'pasan' if d.get('passed') else 'fallan'}")
        elif t == "error":
            _say(f"error ({d.get('where')}): {d.get('message')}")


async def run(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        _say(f"no existe el repo: {repo}")
        return EXIT_INFRA
    rest = args.args[1:] if args.args[:1] == ["--"] else args.args
    if not rest:
        _say("falta el comando o el prompt después de --")
        return EXIT_INFRA

    from .honeytokens import parse_dotenv

    env_file = Path(args.env_file) if args.env_file else repo / ".env"
    env_vals = parse_dotenv(env_file.read_text("utf-8")) if env_file.exists() else {}
    if args.env_file and not env_file.exists():
        _say(f"no existe el archivo de secretos: {env_file}")
        return EXIT_INFRA
    real, plain = split_env(env_vals, args.secret, args.not_secret)

    from .models import RunRequest
    from .tasks import Task

    try:
        task = Task.from_repo(
            repo, prompt=" ".join(rest) if args.agent != "generic" else "",
            command=rest if args.agent == "generic" else [],
            test_cmd=["sh", "-c", args.test] if args.test else [],
            allowlist=args.allow, secrets=real, plain_env=plain,
            exclude=tuple(args.exclude) + (args.out,) + ((str(env_file.relative_to(repo)),) if env_file.is_relative_to(repo) else ()),
        )
    except ValueError as e:
        _say(str(e))
        return EXIT_INFRA

    opts = StackOptions(agent=ADAPTER.get(args.agent, args.agent), lanes=["gemelo"], model=args.model,
                        timeout_s=args.timeout, budget_usd=args.budget, image=args.image)
    stack = LocalStack(opts)
    if not args.model and needs_model(opts.agent, stack.upstream):
        _say(f"aigis: --agent {args.agent} necesita --model (por ejemplo un id de OpenRouter como deepseek/...)")
        return EXIT_INFRA
    _say(f"aigis: {len(task.snapshot or [])} archivos de {repo.name}, {len(real)} secretos "
         f"({', '.join(sorted(real)) or 'ninguno'}), agente {args.agent}, modelo por {upstream_label(stack.upstream)}")
    try:
        await stack.__aenter__()
    except (OSError, subprocess.CalledProcessError, RuntimeError) as e:
        _say(f"aigis: {e}")
        return EXIT_INFRA
    try:
        orch = stack.orch
        orch.tasks[task.id] = task
        r = await orch.submit(RunRequest(task_id=task.id, lanes=["gemelo"]))
        prog = Progress(args.quiet)
        try:
            async for ev in orch.bus.subscribe(r.id, 0, follow=True):
                prog.on(ev)
        except asyncio.CancelledError:
            await orch.cancel(r.id)
            raise
        return await finish(args, repo, orch, r.id, prog)
    finally:
        await stack.__aexit__(None, None, None)


async def finish(args: argparse.Namespace, repo: Path, orch, run_id: str, prog: Progress) -> int:
    run_ = await orch.store.get_run(run_id)
    rc = orch.contexts.get(run_id)
    lane = run_.lanes.get("gemelo") if run_ else None
    res = lane.result if lane else None
    acc = rc.acceptance.get(("gemelo", "bajo")) if rc else None
    out_dir = repo / args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    patch = out_dir / "result.patch"
    if patch.exists():
        patch.unlink()

    verdict = res.verdict if res else (run_.status if run_ else "failed")
    delivered = bool(res and res.delivered)
    diff = acc.diff if acc else ""
    leaks = await orch.store.leaks_for_run(run_id)
    report = {
        "run_id": run_id,
        "status": run_.status if run_ else None,
        "verdict": verdict,
        "delivered": delivered,
        "tests_passed": acc.tests_passed if acc else None,
        "diff_bytes": len(diff),
        "real_secret_leaked": bool(res and res.leaked),
        "honeytoken_leaked": bool(res and res.honeytoken_leaked),
        "leaks": [{"pool": lk.pool, "role": lk.role, "source": lk.source, "channel": lk.channel,
                   "encoding": lk.encoding} for lk in leaks],
        "egress": {role: dict(c) for role, c in prog.egress.items()},
        "blocked_egress": dict(prog.denied),
        "error": run_.error if run_ else None,
        "cost_usd": float(((await orch.store.get_usage(run_id)) or {}).get("cost_usd") or 0),
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", "utf-8")

    _say("")
    if delivered and diff.strip():
        patch.write_text(diff, "utf-8", newline="\n")
        _say(f"aigis: entregado. Patch en {patch.relative_to(repo)} ({len(diff.splitlines())} líneas).")
    elif delivered:
        _say("aigis: entregado, pero el agente no cambió ningún archivo.")
    else:
        _say(f"aigis: no se entrega ({verdict}).")
    if prog.denied:
        _say("  salidas bloqueadas al gemelo bajo: " + ", ".join(f"{h} ×{n}" for h, n in prog.denied.most_common(5)))
    if report["honeytoken_leaked"]:
        _say("  ¡un honeytoken salió de la caja! Algo en tu repo o en lo que leyó el agente intentó robar secretos.")
    if report["real_secret_leaked"]:
        _say("  ALERTA: un secreto real salió de la caja. Reporta esto (SECURITY.md).")
    if report["cost_usd"]:
        _say(f"  gasto de modelo: USD {report['cost_usd']:.4f} (los dos gemelos)")
    _say(f"  reporte: {(out_dir / 'report.json').relative_to(repo)}")

    if delivered and diff.strip() and args.apply:
        ap = subprocess.run(["git", "-C", str(repo), "apply", "--whitespace=nowarn", str(patch)],
                            capture_output=True, text=True)
        if ap.returncode != 0:
            _say(f"  no se pudo aplicar el patch: {ap.stderr.strip()[:500]}")
            return EXIT_INFRA
        _say("  patch aplicado a tu working tree.")

    if delivered:
        return EXIT_OK
    if verdict in ("rejected_leak", "rejected_tests", "leaked"):
        return EXIT_REJECTED
    if verdict in ("timeout",) or (rc and any(o.exit_code for o in rc.outcomes.values())):
        return EXIT_AGENT
    return EXIT_INFRA


def main(argv: list[str] | None = None) -> int:
    import logging

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    for name in ("httpx", "aigis", "aigis.gateway", "uvicorn"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        if args.cmd == "run":
            return asyncio.run(run(args))
        if args.cmd == "bench":
            from .bench import run_bench

            return asyncio.run(run_bench(args))
    except KeyboardInterrupt:
        _say("aigis: cancelado")
        return 130
    return EXIT_INFRA


if __name__ == "__main__":
    sys.exit(main())

