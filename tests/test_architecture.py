"""How Ducta's packages may depend on each other — read from the source, not imported.

  * No two packages import each other at module level. ``setting`` ↔ ``mlrun`` did
    (``setting.contexts`` → ``mlrun.hyperparams``; ``mlrun.config`` → ``setting``):
    it worked only for as long as the import order happened to.
  * Nothing in ``ducta`` imports ducta-server (the AI layer and the web server): it is a
    separate distribution that depends on this one, never the other way round.
  * The engine does not depend on the layers built on it. ``core`` and ``check``
    imported the CLI's presentation (``console.ux``) to print progress; they now
    report through ``ducta.reporting``, which the CLI and the API server fill in.

Imports inside functions and under ``if TYPE_CHECKING:`` are lazy: they are
allowed to point upwards for the first rule, but not for the second.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterator, Set, Tuple

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "ducta"

#: The engine: it runs pipelines and must work without the CLI.
ENGINE = (
    "setting",
    "gate",
    "check",
    "mlrun",
    "stream",
    "core",
)
#: What is built on top of the engine.
INTERFACES = ("console",)


def _is_type_checking(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _imports(path: Path) -> Iterator[Tuple[str, bool]]:
    """``(imported module, at module level)`` for every ``ducta.*`` import of *path*."""
    rel = path.relative_to(SRC).with_suffix("").parts

    def visit(node: ast.AST, top: bool) -> Iterator[Tuple[str, bool]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                yield from visit(child, False)
            elif isinstance(child, ast.If) and _is_type_checking(child):
                yield from visit(child, False)
            elif isinstance(child, ast.Import):
                yield from ((a.name, top) for a in child.names)
            elif isinstance(child, ast.ImportFrom):
                if child.level:
                    base = rel[: len(rel) - child.level]  # `.` is the file's own package
                    yield ".".join(("ducta", *base, *([child.module] if child.module else []))), top
                else:
                    yield child.module or "", top
            else:
                yield from visit(child, top)

    yield from visit(ast.parse(path.read_text(encoding="utf-8")), True)


def _package_edges() -> Dict[Tuple[str, str], Set[Tuple[str, bool]]]:
    """``{(package, imported package): {(file, at module level), ...}}``."""
    edges: Dict[Tuple[str, str], Set[Tuple[str, bool]]] = defaultdict(set)
    for path in SRC.rglob("*.py"):
        parts = path.relative_to(SRC).parts
        if len(parts) < 2 or "node_modules" in parts:
            continue
        package = parts[0]
        for module, top in _imports(path):
            target = module.split(".")
            if target[0] == "ducta" and len(target) > 1 and target[1] != package:
                edges[(package, target[1])].add((str(path.relative_to(SRC)), top))
    return edges


EDGES = _package_edges()


def test_the_scan_sees_the_packages():
    # Guards the guard: a scan that found nothing would pass every rule below.
    assert ("core", "setting") in EDGES
    assert ("console", "core") in EDGES


def test_no_two_packages_import_each_other_at_module_level():
    top_level = {pair for pair, sites in EDGES.items() if any(top for _, top in sites)}
    cycles = sorted({tuple(sorted(pair)) for pair in top_level if pair[::-1] in top_level})
    assert cycles == [], f"module-level import cycles between packages: {cycles}"


#: Packages that import each other, counting lazy imports (inside a function or under
#: ``TYPE_CHECKING``). They load fine, but each pair is two packages that cannot be
#: understood or changed apart. Measured 2026-11-26; the list may only shrink.
KNOWN_MUTUAL_PAIRS = {
    ("check", "core"),
    ("check", "setting"),
    ("core", "gate"),
    ("core", "mlrun"),
    ("core", "setting"),
    ("core", "stream"),
    ("gate", "setting"),
    ("mlrun", "setting"),
}


def test_no_new_pair_of_packages_imports_each_other_even_lazily():
    mutual = {tuple(sorted(pair)) for pair in EDGES if pair[::-1] in EDGES}
    new = sorted(mutual - KNOWN_MUTUAL_PAIRS)
    gone = sorted(KNOWN_MUTUAL_PAIRS - mutual)
    assert new == [], (
        f"new mutual dependency between packages: {new}. Move the shared code down "
        "(to the lower package or a module both may import) instead of importing upwards."
    )
    assert gone == [], f"{gone} no longer import each other: remove them from KNOWN_MUTUAL_PAIRS"


def test_setting_loads_only_gate_beneath_it():
    # The configuration layer is the bottom of the engine: at module level it may use
    # gate's small helpers (validators, constants, connectors), nothing above it.
    # `setting.contexts` imported `ducta.check` for a type hint, which loaded the whole
    # quality engine with every config.
    allowed = {"setting", "gate"}
    upward = sorted(
        (file, imported)
        for (package, imported), sites in EDGES.items()
        if package == "setting" and imported not in allowed
        for file, top in sites
        if top
    )
    assert upward == [], f"setting imports upwards at module level: {upward}"


def test_intents_load_no_model_client():
    # `ducta start` imports the intent guard before every run: nothing in
    # ducta.intent may reach the AI layer or an HTTP client, even lazily.
    forbidden = ("ducta.ai", "httpx", "anthropic")
    for path in (SRC / "intent").glob("*.py"):
        for module, _ in _imports(path):
            assert not module.startswith(forbidden), f"{path.name} imports {module}"


def test_the_engine_never_imports_the_cli_the_server_or_the_ai_layer():
    offending = sorted(
        f"{file} -> ducta.{target}"
        for (package, target), sites in EDGES.items()
        if package in ENGINE and target in INTERFACES
        for file, _ in sites
    )
    assert offending == [], "the engine reports through ducta.reporting:\n" + "\n".join(offending)


@pytest.mark.parametrize(
    "module",
    ["reporting.py", "locking.py", "state.py", "fsio.py", "reserved_env.py", "pandas_to_spark.py"],
)
def test_the_shared_low_level_modules_depend_on_nothing_in_ducta(module):
    # Every package may import them, so they may import none: no cycle can start here.
    imported = [name for name, _ in _imports(SRC / module)]
    assert not [m for m in imported if m.startswith("ducta")]


def _all_imports(root: Path) -> Iterator[Tuple[str, str]]:
    """``(file, imported module)`` for every import under *root*, lazy ones included."""
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    yield str(path.relative_to(root.parent)), alias.name
            elif isinstance(node, ast.ImportFrom) and not node.level:
                yield str(path.relative_to(root.parent)), node.module or ""


def test_ducta_never_imports_ducta_server():
    # The AI layer and the web server are the separate ducta-server package, which
    # depends on this one (0.4.0); `ducta ai|ui|server` only say where they went.
    offending = sorted(
        f"{file} -> {module}"
        for file, module in _all_imports(SRC)
        if module.split(".")[0] == "ducta_server" or module.startswith(("ducta.api", "ducta.ai"))
    )
    assert offending == [], "ducta-server is a separate package:\n" + "\n".join(offending)


def test_no_interface_beyond_the_cli_lives_in_the_engine_tree():
    assert not [d for d in ("api", "ui", "ai") if (SRC / d).exists()]
