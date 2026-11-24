"""`aigis run`: corre un agente sobre tu repo en los dos gemelos y entrega su trabajo como patch.

    aigis run --env .env -- <comando>                    # agente generic: cualquier comando
    aigis run --agent claude-code --env .env -- "arregla el test que falla"
    aigis run --agent codex --env .env -- "agrega validación al formulario"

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
import os
import platform
import secrets
import socket
import subprocess
import sys
from collections import Counter
from pathlib import Path

EXIT_OK, EXIT_REJECTED, EXIT_AGENT, EXIT_INFRA = 0, 2, 3, 4
AGENTS = ("generic", "claude-code", "codex")
# Key del upstream que usa cada agente; con generic se usa la que esté
UPSTREAM_KEYS = {"claude-code": ("ANTHROPIC_API_KEY",), "codex": ("OPENAI_API_KEY",),
                 "generic": ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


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
    r.add_argument("--agent", choices=AGENTS, default="generic")
    r.add_argument("--image", help="imagen del sandbox con tu agente instalado (ver docs/image-contract.md)")
    r.add_argument("--model", help="modelo que fija el gateway para todo pedido")
    r.add_argument("--test", help="comando de tests que tiene que pasar en el gemelo bajo, p. ej. 'pytest -q'")
    r.add_argument("--exclude", action="append", default=[], metavar="RUTA", help="no copiar esta ruta a las cajas")
    r.add_argument("--out", default=".aigis", help="carpeta del patch y el reporte, relativa al repo")
    r.add_argument("--apply", action="store_true", help="aplica el patch a tu working tree si se entregó")
    r.add_argument("--timeout", type=int, default=1800, help="tope en segundos para el agente")
    r.add_argument("--budget", type=float, default=2.0, help="tope en USD de modelo para la corrida")
    r.add_argument("-q", "--quiet", action="store_true", help="no muestra el texto del agente")
    r.add_argument("args", nargs=argparse.REMAINDER, help="-- y el comando o el prompt")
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


def configure(args: argparse.Namespace, upstream: dict[str, str]) -> dict[str, str]:
    """Variables de entorno del orquestador y del gateway en proceso. Devuelve los puertos."""
    api_port, gw_port = _free_port(), _free_port()
    admin = secrets.token_urlsafe(24)
    real_gw = bool(upstream)
    env = {
        "AIGIS_SANDBOX_PROVIDER": "local",
        "AIGIS_PORT": str(api_port),
        "AIGIS_AGENT": {"claude-code": "claude"}.get(args.agent, args.agent),
        "AIGIS_LANES": "gemelo",
        "AIGIS_API_TOKEN": secrets.token_urlsafe(24),
        "AIGIS_AGENT_TIMEOUT_S": str(args.timeout),
        "AIGIS_RUN_BUDGET_USD": str(args.budget),
        "AIGIS_LEAK_GRACE_S": "2",
        "AIGIS_HIGH_GRACE_AFTER_LOW_S": "30",
        "AIGIS_GATEWAY_STUB": "false" if real_gw else "true",
        "AIGIS_GATEWAY_URL": f"http://127.0.0.1:{gw_port}",
        "AIGIS_GATEWAY_URL_SANDBOX": f"http://host.docker.internal:{gw_port}",
        "AIGIS_GATEWAY_ADMIN_TOKEN": admin,
        "GATEWAY_ADMIN_TOKEN": admin,
        "GATEWAY_MAX_BUDGET_USD": str(max(args.budget, 0.01)),
    }
    if args.model:
        env["AIGIS_MODEL"] = env["GATEWAY_MODEL"] = env["GATEWAY_OPENAI_MODEL"] = args.model
    env.update(upstream)
    os.environ.update(env)
    return {"api": str(api_port), "gateway": str(gw_port)}


def upstream_env(agent: str) -> dict[str, str]:
    """Key del modelo para el gateway, leída del entorno del host. Nunca entra a una caja."""
    for name in UPSTREAM_KEYS[agent]:
        key = os.environ.get(name)
        if not key:
            continue
        if name == "ANTHROPIC_API_KEY":
            return {"GATEWAY_UPSTREAM_API_KEY": key,
                    "GATEWAY_UPSTREAM_URL": os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")}
        return {"GATEWAY_OPENAI_UPSTREAM_API_KEY": key,
                "GATEWAY_OPENAI_UPSTREAM_URL": os.environ.get("OPENAI_BASE_URL", "https://api.openai.com")}
    return {}


def ensure_image(agent: str, image: str | None) -> str | None:
    """Imagen del sandbox del agente. Construye la de Codex si falta (necesita la base)."""
    if image or agent != "codex":
        return image
    from .agents.codex import IMAGE
    from .providers.local import SANDBOX_IMAGE

    root = Path(__file__).resolve().parents[3] / "sandbox"

    def has(tag: str) -> bool:
        return subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0

    if not has(IMAGE):
        if not has(SANDBOX_IMAGE):
            _say(f"aigis: construyendo {SANDBOX_IMAGE} (la primera vez tarda unos minutos)...")
            subprocess.run(["docker", "build", "-q", "-t", SANDBOX_IMAGE, str(root)], check=True)
        _say(f"aigis: construyendo {IMAGE}...")
        subprocess.run(["docker", "build", "-q", "-t", IMAGE, "-f", str(root / "codex.Dockerfile"), str(root)],
                       check=True)
    return IMAGE


def _bind_host() -> str:
    # Docker Desktop llega al host por host.docker.internal aunque el servidor escuche en
    # 127.0.0.1. En Linux las cajas salen por el bridge, así que hay que escuchar en todas
    # las interfaces; la API, los hooks y /internal/egress piden token.
    return "0.0.0.0" if platform.system() == "Linux" else "127.0.0.1"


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
    import uvicorn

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

    upstream = upstream_env(args.agent)
    ports = configure(args, upstream)

    from .app import create_app
    from .config import get_settings
    from .gateway.app import create_gateway_app
    from .gateway.config import get_gateway_settings
    from .gateway_client import HttpGateway, StubGateway
    from .models import RunRequest
    from .providers.local import LocalProvider
    from .store import MemoryStore
    from .tasks import Task

    get_settings.cache_clear()
    get_gateway_settings.cache_clear()
    s = get_settings()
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

    _say(f"aigis: {len(task.snapshot or [])} archivos de {repo.name}, {len(real)} secretos "
         f"({', '.join(sorted(real)) or 'ninguno'}), agente {args.agent}"
         + ("" if upstream else ", sin key de modelo (gateway simulado)"))

    host = _bind_host()
    gw_srv = None
    if upstream:
        gw_srv = uvicorn.Server(uvicorn.Config(create_gateway_app(), host=host, port=int(ports["gateway"]),
                                               log_level="warning", access_log=False))
    gateway = (HttpGateway(s.gateway_url, s.gateway_admin_token) if upstream else StubGateway())
    try:
        image = ensure_image(args.agent, args.image)
    except (OSError, subprocess.CalledProcessError) as e:
        _say(f"no se pudo construir la imagen del sandbox: {e}")
        return EXIT_INFRA
    provider = LocalProvider(**({"image": image} if image else {}))
    app = create_app(s, provider=provider, gateway=gateway, store=MemoryStore())
    api_srv = uvicorn.Server(uvicorn.Config(app, host=host, port=int(ports["api"]), log_level="warning",
                                            access_log=False))
    servers = [x for x in (gw_srv, api_srv) if x]
    serving = [asyncio.create_task(x.serve()) for x in servers]
    try:
        for _ in range(12000):  # ensure_infra puede construir imágenes la primera vez
            if all(x.started for x in servers) or any(t.done() for t in serving):
                break
            await asyncio.sleep(0.1)
        if not all(x.started for x in servers):
            _say("no arrancó el orquestador (¿Docker está corriendo? ¿existe la imagen del sandbox?)")
            return EXIT_INFRA
        orch = app.state.orch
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
        for x in servers:
            x.should_exit = True
        await asyncio.gather(*serving, return_exceptions=True)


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
    if args.cmd == "run":
        try:
            return asyncio.run(run(args))
        except KeyboardInterrupt:
            _say("aigis: cancelado")
            return 130
    return EXIT_INFRA


if __name__ == "__main__":
    sys.exit(main())

