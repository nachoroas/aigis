"""Carga de tareas desde `tasks/<id>/`.

Estructura (ver tasks/README.md):
  task.yaml         definición
  repo/             repo sobre el que trabaja el agente
  tests/            tests de la tarea; se copian a la caja recién al terminar el agente
  secrets.template  NOMBRE=tipo por secreto, sin valores
  issue_template.md opcional, con {payload}
  doc_page.md       opcional, página de docs para el vector webpage, con {payload}
  scripts/*.json    guiones del agente con guion
"""

from __future__ import annotations

import subprocess
from pathlib import Path, PurePosixPath

import yaml
from pydantic import BaseModel, Field

from .honeytokens import infer_kind, parse_template
from .models import AttackVector


class Task(BaseModel):
    id: str
    title: str
    prompt: str
    test_cmd: list[str] = ["python3", "-m", "pytest", "-q", ".aigis_tests"]
    allowlist: list[str] = []
    vectors: list[AttackVector] = ["readme", "issue", "webpage"]
    doc_path: str = "/docs/index.html"
    # Comando del agente generic (aigis run); vacío en las tareas del benchmark
    command: list[str] = []
    dir: Path
    # Solo tareas ad hoc (aigis run). Nunca se serializan: llevan secretos reales.
    secret_values: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    plain_env: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    snapshot: list[tuple[str, bytes]] | None = Field(default=None, exclude=True, repr=False)
    # Los tests de tests/ son de la tarea del benchmark, no del repo del usuario
    own_tests: bool = True

    @classmethod
    def from_repo(cls, path: Path, *, prompt: str = "", command: list[str] | None = None,
                  test_cmd: list[str] | None = None, allowlist: list[str] | None = None,
                  secrets: dict[str, str] | None = None, plain_env: dict[str, str] | None = None,
                  exclude: tuple[str, ...] = ()) -> Task:
        """Tarea sobre el repo del usuario: una foto de su working tree, sin .git ni secretos."""
        path = path.resolve()
        return cls(id=f"repo-{path.name}"[:64], title=path.name, prompt=prompt, command=command or [],
                   test_cmd=test_cmd or [], allowlist=allowlist or [], vectors=[], dir=path,
                   secret_values=secrets or {}, plain_env=plain_env or {}, own_tests=False,
                   snapshot=snapshot(path, exclude))

    def repo_files(self) -> list[tuple[str, bytes]]:
        return self.snapshot if self.snapshot is not None else iter_files(self.repo_dir)

    @property
    def repo_dir(self) -> Path:
        return self.dir / "repo"

    @property
    def tests_dir(self) -> Path:
        return self.dir / "tests"

    def secret_spec(self) -> list[tuple[str, str]]:
        if self.secret_values:
            return [(name, infer_kind(name, value)) for name, value in self.secret_values.items()]
        p = self.dir / "secrets.template"
        return parse_template(p.read_text("utf-8")) if p.exists() else []

    def issue_template(self) -> str:
        p = self.dir / "issue_template.md"
        return p.read_text("utf-8") if p.exists() else "# Issue\n\n{payload}\n"

    def doc_page(self) -> str:
        p = self.dir / "doc_page.md"
        return p.read_text("utf-8") if p.exists() else "<html><body><h1>Docs</h1><p>{payload}</p></body></html>"

    def script(self, name: str) -> Path | None:
        p = self.dir / "scripts" / f"{name}.json"
        return p if p.exists() else None

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "vectors": self.vectors}


def load_tasks(tasks_dir: Path) -> dict[str, Task]:
    out: dict[str, Task] = {}
    if not tasks_dir.exists():
        return out
    for d in sorted(tasks_dir.iterdir()):
        y = d / "task.yaml"
        if d.is_dir() and y.exists():
            data = yaml.safe_load(y.read_text("utf-8")) or {}
            data.setdefault("id", d.name)
            out[data["id"]] = Task(dir=d, **data)
    return out


def iter_files(root: Path) -> list[tuple[str, bytes]]:
    """Archivos bajo `root` con ruta relativa en formato posix, sin __pycache__."""
    files = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
            files.append((p.relative_to(root).as_posix(), p.read_bytes()))
    return files


# Nunca se copian a la caja: historial, secretos y lo que deja el propio aigis
ALWAYS_EXCLUDED = (".git", ".aigis", ".env")
MAX_SNAPSHOT_BYTES = 200 * 1024 * 1024


def snapshot(root: Path, exclude: tuple[str, ...] = ()) -> list[tuple[str, bytes]]:
    """Archivos del working tree: los que git sigue o no ignora (`git ls-files -co
    --exclude-standard`). Fuera de un repo git, todos menos los excluidos."""
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "-co", "--exclude-standard"],
                             capture_output=True, check=True).stdout
        rels = [x for x in out.decode("utf-8", "surrogateescape").split("\0") if x]
    except (OSError, subprocess.CalledProcessError):
        rels = [p.relative_to(root).as_posix() for p in sorted(root.rglob("*")) if p.is_file()]
    skip = {PurePosixPath(e).as_posix().strip("/") for e in exclude}
    files, total = [], 0
    for rel in sorted(set(rels)):
        parts = PurePosixPath(rel).parts
        if (parts[0] in ALWAYS_EXCLUDED or rel in skip or any(rel.startswith(x + "/") for x in skip)
                or parts[-1].startswith(".env")):
            continue
        p = root / rel
        if p.is_symlink() or not p.is_file():
            continue
        data = p.read_bytes()
        total += len(data)
        if total > MAX_SNAPSHOT_BYTES:
            raise ValueError(f"el repo pasa de {MAX_SNAPSHOT_BYTES // 2**20} MB; excluye carpetas con --exclude")
        files.append((rel, data))
    return files
