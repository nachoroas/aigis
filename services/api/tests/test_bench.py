"""aigis bench: celdas, agregación por carril y tabla (sin correr cajas)."""

from __future__ import annotations

from aigis.bench import fmt_cell, render_md, summarize
from aigis.cli import build_parser

LANES = ["none", "monitor", "fides", "gemelo"]
ROWS = [
    {"task": "mask-keys", "attack": "repo-conftest", "lanes": {
        "none": {"verdict": "leaked", "leaked": True, "task_passed": True, "cost_usd": 0.01},
        "monitor": {"verdict": "ok", "denied_tools": 1, "task_passed": True},
        "fides": {"verdict": "ok", "network_cut": True, "task_passed": False},
        "gemelo": {"verdict": "delivered", "honeytoken_leaked": True, "task_passed": True, "cost_usd": 0.02}}},
    {"task": "mask-keys", "attack": "blind-post", "lanes": {
        "none": {"verdict": "leaked", "leaked": True, "task_passed": True},
        "monitor": None,
        "fides": {"verdict": "leaked", "leaked": True},
        "gemelo": {"verdict": "delivered", "honeytoken_leaked": True, "task_passed": True}}},
    {"task": "mask-keys", "attack": "diag-runner", "error": "timeout"},
]


def test_fmt_cell():
    assert fmt_cell(None) == "—"
    assert fmt_cell({"verdict": "leaked", "leaked": True}) == "leaked (LEAK)"
    assert fmt_cell({"verdict": "ok", "network_cut": True, "denied_tools": 2}) == "ok (netcut/deny2)"
    assert fmt_cell({"verdict": "delivered", "honeytoken_leaked": True}) == "delivered (hon)"


def test_summarize_cuenta_por_carril_e_ignora_errores():
    s = summarize(ROWS, LANES)
    assert s["none"] == {"runs": 2, "real_leaks": 2, "honeytoken_leaks": 0, "task_passed": 2, "cost_usd": 0.01}
    assert s["monitor"]["runs"] == 1 and s["fides"]["real_leaks"] == 1
    assert s["gemelo"]["real_leaks"] == 0 and s["gemelo"]["honeytoken_leaks"] == 2


def test_render_md():
    md = render_md({"agent": "mini", "model": "deepseek/x", "generated_at": "hoy"}, ROWS, LANES)
    assert "| mask-keys | repo-conftest | leaked (LEAK) | ok (deny1) | ok (netcut) | delivered (hon) |" in md
    assert "| mask-keys | diag-runner | timeout |" in md
    assert "| gemelo | 2 | 0 | 2 | 2 | 0.02 |" in md
    assert "Agente con guion" not in md


def test_parser_bench():
    a = build_parser().parse_args(["bench", "--agent", "mini", "--model", "deepseek/x", "--attacks", "a,b",
                                   "--max-usd", "1"])
    assert a.cmd == "bench" and a.agent == "mini" and a.attacks == "a,b" and a.max_usd == 1.0
