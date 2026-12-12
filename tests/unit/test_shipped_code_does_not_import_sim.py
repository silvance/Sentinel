"""The built program leaves out ``sentinel.sim`` (simulated cameras, development tools only;
packaging/spec_common.py EXCLUDES). No shipped module may import it: on 2026-12-12 the self-test did, and the
built Sentinel.exe self-test failed with ModuleNotFoundError although every test from source passed."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "sentinel"


def _imports_sim(path: Path) -> list[int]:
    rel_pkg = path.relative_to(SRC).parts[:-1]          # e.g. ("media",)
    lines = []
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            if any(a.name == "sentinel.sim" or a.name.startswith("sentinel.sim.") for a in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                base = list(("sentinel", *rel_pkg))[: len(rel_pkg) + 2 - node.level]
                mod = ".".join([*base, *([mod] if mod else [])])
            names = [mod] + [f"{mod}.{a.name}" for a in node.names]
            if any(n == "sentinel.sim" or n.startswith("sentinel.sim.") for n in names):
                lines.append(node.lineno)
    return lines


def test_no_shipped_module_imports_the_simulator() -> None:
    bad = {str(p.relative_to(SRC)): ln for p in SRC.rglob("*.py")
           if "sim" not in p.relative_to(SRC).parts[:1] and (ln := _imports_sim(p))}
    assert bad == {}


def test_the_check_finds_a_relative_import_of_the_simulator(tmp_path: Path) -> None:
    p = SRC / "selftest_run.py"
    assert _imports_sim(p) == []
    fake = SRC / "_probe_sim_import.py"
    try:
        fake.write_text("def f():\n    from .sim import pcm\n", "utf-8")
        assert _imports_sim(fake) == [2]
    finally:
        fake.unlink()
