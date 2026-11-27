"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0

New nodes for an existing pipeline: the model continues it, Ducta keeps the
rest as it is.

The model sees the pipeline's file and the modules its nodes run, whole, and
answers with only what it adds: the new nodes, the new imports and functions.
Ducta puts them into the files as they are (:func:`complete_answer`; an answer
that repeats the files whole is taken too), so the model cannot drop or alter
an existing line by copying it wrong. :func:`existing_changes` —
without a model — compares the answer with the files as they are: every
existing node, every top-level key of the pipeline (``depends_on`` may only
grow) and every statement of the existing modules must be there unchanged.
What it finds goes back to the model like a validation error; ``apply_draft``
asks it again, so even a hand-edited draft cannot change an existing node. The
code it adds is held to Ducta's review (:func:`ducta.ai.review_rules.new_code_problems`: no I/O of
its own, no ``collect()``, no credential), as Architect's modules are.

The pipeline file in the draft is Ducta's: the new nodes (and new
``depends_on`` entries) are added to the file as it is, with
:func:`ducta.ai.yaml_edit.edit_yaml` — its comments and layout kept, so the
diff shows only what was added.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import yaml  # type: ignore[import-untyped]

from ducta.ai.builder import (
    BASE_PROMPT,
    MAX_EDITABLE_CHARS,
    assemble,
    find_pipeline_file,
    fix_scope,
)
from ducta.ai.context import MAX_CHARS, build_context, refuse_credentials
from ducta.ai.draft_paths import is_pipeline_file, where_code_goes
from ducta.ai.drafts import Attempt, Draft, read_text, text_sha
from ducta.ai.errors import AIConfigError
from ducta.ai.format_notes import notes_for
from ducta.ai.loop import (
    MIN_CONTEXT_CHARS,
    REWRITE,
    Assembled,
    ParsedAnswer,
    Scope,
    message_budget,
    run_loop,
    too_large,
)
from ducta.ai.providers import LLMProvider
from ducta.ai.review_rules import new_code_problems

EXTEND_RULES = """Rules — you are EXTENDING an existing pipeline with NEW nodes. \
Answer with ONLY what you add; Ducta adds it to the files as they are:
- The pipeline file's block holds a `nodes:` mapping with ONLY the new nodes \
(and a `depends_on:` list with only the pipelines you add, if any). Never \
repeat or change an existing node or key.
- New node names are unique in the whole project. New nodes may read any \
dataset of this pipeline or of the catalog.
- New functions go in a module this pipeline already runs — its block holds \
ONLY the new imports and the new functions, with new names — or in a NEW \
module in the project's code folder.
- New datasets go in a ```yaml catalog block; never redeclare an existing one.
- Explain what you added in one or two lines, in the language of the request.
"""

EXTEND_PROMPT = BASE_PROMPT + EXTEND_RULES
AGAIN_EXTEND = (
    "answer again with the pipeline file's block (a `nodes:` mapping with ONLY the new nodes) "
    "and, for every module you add to, a block with ONLY its new imports and functions."
)


def extend_scope(root: Path, pipeline: str) -> Scope:
    """The pipeline's file and its modules may change — by additions only."""
    base = fix_scope(root, pipeline)
    return Scope(access=REWRITE, editable=base.editable, draft_kind="extend", pipeline=pipeline)


def _nodes(doc: Any) -> Dict[str, Any]:
    nodes = doc.get("nodes") if isinstance(doc, dict) else None
    return nodes if isinstance(nodes, dict) else {}


def _is_node(spec: Any) -> bool:
    """A mapping with ``run`` (a transform) or a ``kind`` and its block (an ingest, a stream)."""
    if not isinstance(spec, dict):
        return False
    kind = spec.get("kind")
    return isinstance(spec.get("run"), str) or (
        kind in ("ingest", "stream") and isinstance(spec.get(kind), dict)
    )


def _lift_nodes(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """*new* with each top-level key that is a node — not a key of the file as it is —
    moved under ``nodes``. Small models often write the added node without the
    ``nodes:`` wrapper; the intent (one new node) is not in doubt."""
    lifted = {k: v for k, v in new.items() if k not in old and k != "nodes" and _is_node(v)}
    if not lifted:
        return new
    out = {k: v for k, v in new.items() if k not in lifted}
    out["nodes"] = {**_nodes(new), **lifted}
    return out


def _pipeline_changes(rel: str, before: str, after: str) -> Tuple[List[str], List[str]]:
    """What changed in an existing pipeline file, and the nodes it adds."""
    try:
        old = yaml.safe_load(before) or {}
        new = yaml.safe_load(after) or {}
    except yaml.YAMLError as e:
        return [f"{rel} is not valid YAML: {e}"], []
    if not isinstance(new, dict):
        return [f"{rel} must be a mapping with `nodes`"], []
    out: List[str] = []
    old_nodes, new_nodes = _nodes(old), _nodes(new)
    for name, spec in old_nodes.items():
        if name not in new_nodes:
            out.append(f"{rel}: node {name} is missing; keep every existing node as it is")
        elif new_nodes[name] != spec:
            out.append(f"{rel}: node {name} changed; keep existing nodes exactly as they are")
    for key in set(old) | set(new):
        if key == "nodes":
            continue
        if key == "depends_on":
            before_deps = set(old.get("depends_on") or [])
            after_deps = set(new.get("depends_on") or [])
            if not before_deps <= after_deps:
                out.append(f"{rel}: depends_on lost {', '.join(sorted(before_deps - after_deps))}")
        elif old.get(key) != new.get(key):
            out.append(f"{rel}: `{key}` changed; only new nodes (and depends_on) may be added")
    added = [n for n in new_nodes if n not in old_nodes]
    return out, added


def _name_of(node: ast.stmt) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return f"{node.name}()" if not isinstance(node, ast.ClassDef) else f"class {node.name}"
    return "a statement at module level"


def _root_name(node: ast.AST) -> Optional[str]:
    """``a`` for ``a``, ``a.b`` and ``a[0].b``."""
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _touched(node: ast.AST) -> Set[str]:
    """The names a top-level statement binds or mutates, apart from what a function or class
    body does inside itself: ``def f`` / ``class C`` bind their name, ``x = …`` / ``import y as x``
    bind ``x``, and ``x.attr = …`` / ``x[k] = …`` change the object ``x`` names."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    out: Set[str] = set()
    if isinstance(node, ast.Import):
        out |= {(a.asname or a.name.split(".")[0]) for a in node.names}
    elif isinstance(node, ast.ImportFrom):
        out |= {(a.asname or a.name) for a in node.names}
    elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
        out.add(node.id)
    elif isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
        node.ctx, (ast.Store, ast.Del)
    ):
        root = _root_name(node)
        if root:
            out.add(root)
    for child in ast.iter_child_nodes(node):
        out |= _touched(child)
    return out


def _import_bindings(node: ast.stmt) -> Dict[str, str]:
    """The names an import statement binds and what each one is (``Any`` → ``typing.Any``)."""
    if isinstance(node, ast.Import):
        return {
            (a.asname or a.name.split(".")[0]): (a.name if a.asname else a.name.split(".")[0])
            for a in node.names
        }
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return {(a.asname or a.name): f"{node.module}.{a.name}" for a in node.names}
    return {}


def _module_changes(rel: str, before: str, after: str) -> List[str]:
    """What changed in an existing module: every statement it had must still be there,
    and nothing added may bind or mutate a name the module already had (a later ``def``
    or assignment would replace the original when the module is imported)."""
    new_nodes: List[ast.stmt]
    try:
        new_nodes = ast.parse(after).body
        old_nodes = ast.parse(before).body
    except SyntaxError:
        return []  # not Python (the validator says so), or an existing module that does not parse
    old_dumps = [ast.dump(n) for n in old_nodes]
    out: List[str] = []
    # Statement by statement: each old one must be matched by one of the new.
    unmatched = [(ast.dump(n), n) for n in new_nodes]
    for node, dumped in zip(old_nodes, old_dumps, strict=True):
        found = next((i for i, (d, _n) in enumerate(unmatched) if d == dumped), None)
        if found is None:
            out.append(
                f"{rel}: {_name_of(node)} changed or is missing; keep existing code as it is "
                "and add new functions"
            )
        else:
            del unmatched[found]
    added = [n for _d, n in unmatched]
    taken: Set[str] = set()
    for node in old_nodes:
        taken |= _touched(node)
    taken.discard("__all__")
    imported: Dict[str, str] = {}
    for node in old_nodes:
        imported.update(_import_bindings(node))
    for node in added:
        # Importing a name again from where the module already imports it binds
        # the same object: harmless (``from typing import Any, Dict`` over ``Any``).
        same = {n for n, src in _import_bindings(node).items() if imported.get(n) == src}
        clash = sorted((_touched(node) - same) & taken)
        if clash:
            out.append(
                f"{rel}: {', '.join(clash)} already exist{'s' if len(clash) == 1 else ''} in this "
                "module and the draft binds or changes "
                f"{'it' if len(clash) == 1 else 'them'} again; keep existing code as it is and "
                "give new functions and constants new names"
            )
    return out


def _complete_pipeline(before: str, answer: str) -> str:
    """The pipeline file an additions-only *answer* amounts to: the file as it is, with
    the answer's nodes, ``depends_on`` entries and keys over it. What the answer changes
    stays visible to :func:`existing_changes`; what it leaves out is kept."""
    try:
        old = yaml.safe_load(before) or {}
        new = yaml.safe_load(answer)
    except yaml.YAMLError:
        return answer  # the check says so
    if not isinstance(old, dict) or not isinstance(new, dict):
        return answer
    new = _lift_nodes(old, new)
    full: Dict[str, Any] = {
        **old,
        **{k: v for k, v in new.items() if k not in ("nodes", "depends_on")},
    }
    full["nodes"] = {**_nodes(old), **_nodes(new)}
    deps = list(old.get("depends_on") or [])
    deps += [d for d in new.get("depends_on") or [] if d not in deps]
    if deps:
        full["depends_on"] = deps
    return yaml.safe_dump(full, sort_keys=False, allow_unicode=True)


def _span(node: ast.stmt) -> Tuple[int, int]:
    """The 1-based lines a top-level statement takes, its decorators included."""
    first = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
    return first, getattr(node, "end_lineno", None) or node.lineno


def _complete_module(before: str, answer: str) -> str:
    """The module an additions-only *answer* amounts to: *before* as it is, the answer's new
    imports after its imports and its other new statements at the end.

    An answer that holds every existing statement (the module whole) is taken as it is;
    one that does not parse is left to the validator."""
    try:
        old_nodes = ast.parse(before).body
        new_nodes = ast.parse(answer).body
    except SyntaxError:
        return answer
    old_dumps = {ast.dump(n) for n in old_nodes}
    if old_dumps <= {ast.dump(n) for n in new_nodes}:
        return answer  # the whole module, with what it adds
    lines = answer.splitlines()
    added = [n for n in new_nodes if ast.dump(n) not in old_dumps]

    def text(node: ast.stmt) -> str:
        first, last = _span(node)
        return "\n".join(lines[first - 1 : last])

    imports = [text(n) for n in added if isinstance(n, (ast.Import, ast.ImportFrom))]
    rest = [text(n) for n in added if not isinstance(n, (ast.Import, ast.ImportFrom))]
    out = before.rstrip("\n").splitlines()
    if imports:
        old_imports = [n for n in old_nodes if isinstance(n, (ast.Import, ast.ImportFrom))]
        if old_imports:
            at = max(_span(n)[1] for n in old_imports)
        elif (
            old_nodes
            and isinstance(old_nodes[0], ast.Expr)
            and isinstance(getattr(old_nodes[0], "value", None), ast.Constant)
        ):
            at = _span(old_nodes[0])[1]  # after the module's docstring
        else:
            at = 0
        out[at:at] = imports
    body = "\n".join(out).rstrip("\n")
    if rest:
        body += "\n\n\n" + "\n\n\n".join(rest)
    return body.lstrip("\n") + "\n"


def complete_answer(root: Path, scope: Scope, files: Dict[str, str]) -> Dict[str, str]:
    """*files* with each existing file of *scope* completed from what the answer adds."""
    out = dict(files)
    for rel, text in files.items():
        if rel not in scope.editable:
            continue
        before = read_text(root / rel)
        if before is None:
            continue
        if is_pipeline_file(rel):
            out[rel] = _complete_pipeline(before, text)
        elif rel.endswith(".py"):
            out[rel] = _complete_module(before, text)
    return out


def existing_changes(root: Path, pipeline: str, files: Dict[str, str]) -> List[str]:
    """Why *files* are not a pure extension of *pipeline* (empty: they are)."""
    root = Path(root).resolve()
    scope = extend_scope(root, pipeline)
    out: List[str] = []
    added: List[str] = []
    pipeline_rel = next((r for r in scope.editable if is_pipeline_file(r)), None)
    for rel, text in files.items():
        if rel not in scope.editable:
            continue
        before = read_text(root / rel) or ""
        if rel == pipeline_rel:
            problems, added = _pipeline_changes(rel, before, text)
            out += problems
        elif rel.endswith(".py"):
            out += _module_changes(rel, before, text)
    if pipeline_rel and pipeline_rel not in files and not out:
        out.append(f"The answer has no ```yaml file={pipeline_rel} block with the new nodes")
    elif pipeline_rel in files and not added and not out:
        out.append(f"{pipeline_rel}: no new node; add at least one")
    return out


def extension_summary(root: Path, draft: Draft) -> Dict[str, Any]:
    """What an extension adds, read from its files: nodes (with what they read and
    write), functions and datasets — for the person reviewing it."""
    root = Path(root).resolve()
    nodes: List[Dict[str, Any]] = []
    functions: List[str] = []
    for rel, text in draft.files.items():
        if is_pipeline_file(rel):
            try:
                old = _nodes(yaml.safe_load(read_text(root / rel) or "") or {})
                new = _nodes(yaml.safe_load(text) or {})
            except yaml.YAMLError:
                continue
            for name, spec in new.items():
                if name in old or not isinstance(spec, dict):
                    continue
                inputs = spec.get("inputs") or {}
                nodes.append(
                    {
                        "name": str(name),
                        "inputs": [
                            str(v)
                            for v in (inputs.values() if isinstance(inputs, dict) else inputs)
                        ],
                        "outputs": [str(o) for o in spec.get("outputs") or []],
                        "description": str(spec.get("description") or ""),
                    }
                )
        elif rel.endswith(".py"):
            before = {n.name for n in _top_level_functions(read_text(root / rel) or "")}
            functions += [
                f"{rel}: {n.name}()" for n in _top_level_functions(text) if n.name not in before
            ]
    return {"nodes": nodes, "functions": functions, "datasets": list(draft.new_datasets)}


def _top_level_functions(source: str) -> List[ast.FunctionDef]:
    try:
        return [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)]
    except SyntaxError:
        return []


def _with_additions(before: str, after: str) -> str:
    """*before* with the nodes and ``depends_on`` entries *after* adds — nothing else touched."""
    from ducta.ai.yaml_edit import edit_yaml, mapping

    old, new = yaml.safe_load(before) or {}, yaml.safe_load(after) or {}
    added = {k: v for k, v in _nodes(new).items() if k not in _nodes(old)}
    deps = [d for d in new.get("depends_on") or [] if d not in (old.get("depends_on") or [])]

    def edit(doc: Any) -> None:
        if deps:
            if doc.get("depends_on") is None:
                doc["depends_on"] = mapping(list(deps))
            else:
                doc["depends_on"].extend(deps)
        if doc.get("nodes") is None:
            doc["nodes"] = mapping({})
        for name, spec in added.items():
            doc["nodes"][name] = mapping(spec)

    return edit_yaml(before, edit)


def extend_assembler(root: Path, ctx: Any, scope: Scope) -> Callable[[ParsedAnswer], Assembled]:
    """The usual assembly, then :func:`existing_changes` on what it amounts to."""

    def assemble_extension(answer: ParsedAnswer) -> Assembled:
        out = assemble(root, ctx, answer, scope)
        out.files = complete_answer(root, scope, out.files)
        changes = existing_changes(root, scope.pipeline or "", out.files)
        out.rejected += changes + new_code_problems(root, out.files)
        if not changes:
            for rel in [r for r in out.files if is_pipeline_file(r) and r in scope.editable]:
                out.files[rel] = _with_additions(read_text(root / rel) or "", out.files[rel])
        return out

    return assemble_extension


def extend(
    root: Path,
    pipeline: str,
    request: str,
    provider: LLMProvider,
    *,
    max_attempts: Optional[int] = None,
    on_attempt: Optional[Callable[[Attempt], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Draft:
    """A draft (kind ``extend``) that adds what *request* asks for to *pipeline*."""
    root = Path(root).resolve()
    if not request.strip():
        raise AIConfigError("Say what the new nodes should do")
    scope = extend_scope(root, pipeline)
    ctx = build_context(root)
    if ctx.config_error:
        raise AIConfigError(
            f"The project does not validate now, so new nodes could not be checked: "
            f"{ctx.config_error}. Fix it first (`ducta ai fix {pipeline}` can help)."
        )
    parts = [f"# Pipeline to extend: {pipeline}", "Its files, as they are now:"]
    seen: Dict[str, Optional[str]] = {}
    for rel in sorted(scope.editable):
        lang = "python" if rel.endswith(".py") else "yaml"
        text = read_text(root / rel)
        seen[rel] = text_sha(text)
        refuse_credentials(rel, text, provider)
        parts.append(f"```{lang} file={rel}\n{(text or '').rstrip()}\n```")
    notes = notes_for(read_text(find_pipeline_file(root, pipeline)) or "")
    if notes:
        parts.append(notes)
    parts.append("# What to add\n" + request.strip())
    own = sum(len(x) + 2 for x in parts)
    if own > MAX_EDITABLE_CHARS:
        raise AIConfigError(
            f"Pipeline '{pipeline}' and its modules are too large to send whole "
            f"({own:,} characters; the limit is {MAX_EDITABLE_CHARS:,}). Add the nodes in a "
            "new pipeline that reads its outputs (`ducta ai new`)."
        )
    where = "\n\n" + where_code_goes(root)
    room = max(MIN_CONTEXT_CHARS, MAX_CHARS - own)
    budget = message_budget(provider.config, EXTEND_PROMPT)
    if budget is not None:
        room = min(room, budget - own - len(where) - 2)
        if room < MIN_CONTEXT_CHARS:
            raise too_large(provider.config, own + MIN_CONTEXT_CHARS)
    parts.insert(0, ctx.render(room) + where)
    return run_loop(
        root,
        provider,
        system=EXTEND_PROMPT,
        first_message="\n\n".join(parts),
        scope=scope,
        request=request.strip(),
        max_attempts=max_attempts,
        on_attempt=on_attempt,
        seen=seen,
        should_stop=should_stop,
        assembler=extend_assembler(root, ctx, scope),
        again=AGAIN_EXTEND,
    )


def extend_setup(
    root: Path, draft: Draft
) -> Tuple[Scope, str, Callable[[ParsedAnswer], Assembled], str]:
    """What :func:`ducta.ai.revise.revise` needs to continue an extension's conversation."""
    scope = extend_scope(root, draft.pipeline or "")
    return scope, EXTEND_PROMPT, extend_assembler(root, build_context(root), scope), AGAIN_EXTEND


__all__ = [
    "EXTEND_PROMPT",
    "complete_answer",
    "existing_changes",
    "extend",
    "extend_scope",
    "extend_setup",
    "extension_summary",
]
