"""How the modules of ``ducta.ai`` may depend on each other — read from the source.

* No two modules import each other at module level. ``builder`` ↔ ``kinds`` and
  ``builder`` ↔ ``extend`` did; applying and revising a draft now live in
  ``apply`` and ``revise``, which ``builder`` only re-exports.
* No module takes another's private name (``_x``): what a module shares, it names
  without an underscore.
* What a draft may touch is said once: ``Scope.access`` and ``Scope.draft_kind``.

Imports inside functions and under ``if TYPE_CHECKING:`` are lazy and not counted
for the first rule: the kinds registry (``ai.kinds``) reaches every feature that way.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

SRC = Path(__file__).resolve().parents[2] / "src"
AI = SRC / "ducta" / "ai"


def _module(path: Path) -> str:
    return ".".join(path.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")


def _modules() -> Iterator[Tuple[str, ast.Module]]:
    for path in sorted(AI.rglob("*.py")):
        yield _module(path), ast.parse(path.read_text(encoding="utf-8"))


def _top_level_imports(tree: ast.Module) -> Set[str]:
    return {
        n.module
        for n in tree.body
        if isinstance(n, ast.ImportFrom) and n.module and n.module.startswith("ducta.ai")
    }


def test_no_two_ai_modules_import_each_other_at_module_level():
    graph: Dict[str, Set[str]] = {name: _top_level_imports(tree) for name, tree in _modules()}
    cycles: List[str] = []
    for start in graph:
        stack, seen = [(start, [start])], set()
        while stack:
            here, path = stack.pop()
            for nxt in graph.get(here, ()):
                if nxt == start:
                    cycles.append(" → ".join(path + [start]))
                elif nxt not in seen:
                    seen.add(nxt)
                    stack.append((nxt, path + [nxt]))
    assert not cycles, "\n".join(sorted(set(cycles)))


def test_no_ai_module_imports_another_modules_private_name():
    taken = [
        f"{name}:{node.lineno}: {node.module}.{alias.name}"
        for name, tree in _modules()
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module
        and node.module.startswith("ducta.ai")
        and node.module != name
        for alias in node.names
        if alias.name.startswith("_") and not alias.name.startswith("__")
    ]
    assert not taken, "\n".join(taken)


def test_builder_only_drafts_new_and_fix():
    """``builder`` re-exports the drafting API; it does not depend on what uses it."""
    builder = dict(_modules())["ducta.ai.builder"]
    every = {n.module for n in ast.walk(builder) if isinstance(n, ast.ImportFrom)}
    assert not every & {"ducta.ai.kinds", "ducta.ai.extend", "ducta.ai.proposals"}


def test_a_scope_says_what_it_may_touch_once():
    from ducta.ai.loop import ADD, LISTED, REWRITE, Scope

    fields = set(Scope.__dataclass_fields__)
    assert {"access", "draft_kind"} <= fields and not {"kind", "purpose"} & fields
    assert Scope().access == ADD and {ADD, REWRITE, LISTED} == {"add", "rewrite", "listed"}
