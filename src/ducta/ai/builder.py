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

The ``fix`` draft — a fix for an existing pipeline (:func:`fix`) — and what
every draft that writes pipeline files shares: the format prompt
(:data:`BASE_PROMPT`), how an answer becomes files (:func:`assemble`, new
catalog entries in :func:`catalog_with`) and what a fix may touch
(:func:`fix_scope`). ``ducta ai new`` drafts an intent
(:mod:`ducta.ai.intent.draft`), not files.

Applying and revising any draft are :mod:`ducta.ai.apply` and
:mod:`ducta.ai.revise`; the documented drafting API is re-exported here.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Optional, Set, Tuple

import yaml  # type: ignore[import-untyped]

from ducta.ai.apply import apply_draft
from ducta.ai.context import (
    MAX_CHARS,
    ProjectContext,
    build_context,
    normalize_location,
    refuse_credentials,
)
from ducta.ai.draft_paths import (
    check_path,
    is_pipeline_file,
    modules_run_by,
    place_unnamed,
    where_code_goes,
)
from ducta.ai.drafts import (
    Attempt,
    Draft,
    delete_draft,
    list_drafts,
    load_draft,
    read_text,
    save_draft,
    text_sha,
)
from ducta.ai.errors import AIConfigError, AINotFoundError
from ducta.ai.format_notes import notes_for
from ducta.ai.loop import (
    ADD,
    MIN_CONTEXT_CHARS,
    NEW,
    REWRITE,
    Assembled,
    ParsedAnswer,
    Scope,
    concerns,
    describe_problem,
    message_budget,
    parse_answer,
    run_loop,
    too_large,
    validate_files,
)
from ducta.ai.providers import LLMProvider
from ducta.ai.review_rules import new_code_problems
from ducta.ai.revise import revise
from ducta.project_store.code_index import code_folder
from ducta.redaction import redact
from ducta.setting.project.loader import (
    CATALOG_DIR,
    PIPELINES_DIR,
    catalog_location,
    read_project,
)

BASE_PROMPT = """\
You are the pipeline builder of Ducta, a data-pipeline framework. You write \
format-2 project files that pass Ducta's validator on the first try.

## Format 2, in brief
A pipeline is one YAML file, `pipelines/<name>.yaml`; its name is the file stem.
```yaml
description: One line on what the pipeline does
requires_dates: false          # true only if node functions take start_date/end_date
depends_on: [other.pipeline]   # pipelines that must run first (the ones producing its inputs)
metadata: {tags: [silver]}     # recognised: owner, tags, sla, pii, criticality, docs
nodes:
  layer.node_name:             # unique across the whole project
    description: What this node does
    run: src.module:function   # module path : function name (in the project's code folder)
    inputs: {param_name: catalog.dataset.name}   # parameter of the function -> dataset it receives
    outputs: [catalog.dataset.name]              # what the function returns is written here
    after: [layer.other_node]  # only to order nodes that do not share a dataset
    quality:                   # optional checks on the output
      checks:
        row_count: {min: 1}
        null_rate: {columns: [id], threshold: 0.0}
      gate: {max_errors: 0}
```
An ingest node reads a table from a declared source, with no Python:
```yaml
  bronze.ingest_orders:
    kind: ingest
    ingest: {source: <source name>, table: dbo.orders}
    outputs: [bronze.sales.orders]
```
Every dataset a node reads or writes must be in the catalog. Datasets are \
named `<layer>.<schema>.<table>`; a catalog entry is
```yaml
silver.sales.orders_clean:
  format: parquet              # omit when a catalog default glob already gives one
  description: What a row is
```

## Node functions
A transform node's function takes one parameter per key of `inputs` (same names), \
plus `**kwargs`, and returns the DataFrame written to its single output. Use the \
same DataFrame library and style as the project's example function. Keep functions \
pure: no reads or writes of files, no connections, no prints.

## How to answer
Answer ONLY with fenced blocks, one per file, then at most three short lines \
explaining what you did. The info string names the file:
```yaml file=pipelines/<pipeline>.yaml
...
```
```yaml catalog
<only the NEW datasets, as a YAML mapping>
```
```python file=<code folder>/<module>.py
...
```
The request says which folder is the project's code folder ("Where code goes").
"""

FIX_RULES = """Rules — you are FIXING an existing pipeline:
- Answer with the COMPLETE corrected text of each file you change. Only the files \
listed as editable may change; leave every other file out of your answer.
- Change as little as possible. Keep node, dataset and pipeline names unless the \
name itself is the problem.
- New datasets go in a ```yaml catalog block; new helper functions may go in a NEW module.
- When the problem is in the catalog entry of a dataset this pipeline writes (listed \
under "Catalog entries this fix may change"), put that WHOLE corrected entry in the \
```yaml catalog block. No other existing entry may change.
- Explain the cause in one or two lines, in the language of the request.
"""

FIX_PROMPT = BASE_PROMPT + FIX_RULES

#: What a new dataset's catalog entry may say. Where it lives (``path``,
#: ``table``) is checked apart: see :func:`_catalog_problems`.
_CATALOG_KEYS = {
    "format",
    "description",
    "schema",
    "metadata",
    "quality",
    "incremental",
    "options",
    "read",
    "write",
    "path",
    "table",
}
#: The most a fix may show the model of its editable files, in characters.
MAX_EDITABLE_CHARS = 60_000


def assemble(
    root: Path, ctx: ProjectContext, answer: ParsedAnswer, scope: Scope = NEW
) -> Assembled:
    """The files a parsed answer amounts to, with everything not allowed rejected."""
    out = Assembled()
    out.rejected += place_unnamed(root, answer, scope)
    pipeline = scope.pipeline or _pipeline_name(answer.files) or "ai_draft"
    for rel, text in answer.files.items():
        why = check_path(root, rel, scope)
        if why:
            out.rejected.append(why)
        else:
            current = read_text(root / rel)
            if rel in scope.editable and text == current:
                continue  # returned unchanged: not part of the draft
            out.files[rel] = text
            out.base[rel] = text_sha(current)

    if scope.access == ADD:
        pipelines = [r for r in out.files if is_pipeline_file(r)]
        if not pipelines:
            out.rejected.append("The answer has no ```yaml file=pipelines/<name>.yaml block")
        for extra in pipelines[1:]:
            del out.files[extra]
            out.rejected.append(
                f"{extra}: a draft is ONE new pipeline; put every node in {pipelines[0]}"
            )

    if answer.catalog:
        try:
            entries = yaml.safe_load(answer.catalog)
        except yaml.YAMLError as e:
            out.rejected.append(f"The catalog block is not valid YAML: {e}")
            return out
        if not isinstance(entries, dict):
            out.rejected.append("The catalog block must be a mapping of dataset name → entry")
            return out
        again = [name for name in entries if name in ctx.catalog and name not in scope.datasets]
        if again:
            out.rejected.append(f"Already in the catalog, do not redeclare: {', '.join(again)}")
        rewrite = {k: v for k, v in entries.items() if k in ctx.catalog and k in scope.datasets}
        if rewrite:
            _rewrite_entries(root, ctx, rewrite, out)
        new = {k: v for k, v in entries.items() if k not in ctx.catalog}
        bad = _catalog_problems(new, _outputs_of(out.files), ctx.locations)
        out.rejected += bad.values()
        new = {k: v for k, v in new.items() if k not in bad}
        if new:
            out.new_datasets = list(new)
            rel, text, base = catalog_with(root, new, pipeline)
            if rel in out.files:  # an entry rewritten above lives in the same file
                rel, text, base = catalog_with(root, new, pipeline, text=out.files[rel])
            out.files[rel] = text
            out.base[rel] = base

    if scope.access == REWRITE and not out.files and not out.rejected:
        out.rejected.append("The answer changes nothing; return the corrected files")
    return out


def default_assembler(
    root: Path, ctx: ProjectContext, scope: Scope
) -> Callable[[ParsedAnswer], Assembled]:
    """How ``new`` and ``fix`` answers become a draft: :func:`assemble`, plus the code review.

    The code the draft adds is held to the same review as an extension's or
    Architect's (what was already in a file is not the draft's).
    """

    def assembler(answer: ParsedAnswer) -> Assembled:
        assembled = assemble(root, ctx, answer, scope)
        assembled.rejected += new_code_problems(root, assembled.files)
        return assembled

    return assembler


def _outputs_of(files: Dict[str, str]) -> Set[str]:
    """Datasets the draft's pipeline files write."""
    out: Set[str] = set()
    for rel, text in files.items():
        if not is_pipeline_file(rel):
            continue
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
        nodes = data.get("nodes") if isinstance(data, dict) else None
        for node in (nodes or {}).values() if isinstance(nodes, dict) else []:
            if isinstance(node, dict) and isinstance(node.get("outputs"), list):
                out |= {str(o) for o in node["outputs"]}
    return out


def _catalog_problems(
    entries: Dict[str, Any], outputs: Set[str], locations: Dict[str, str]
) -> Dict[str, str]:
    """Why each of these new catalog entries may not be added, by dataset name."""
    taken_paths = {k: v for k, v in locations.items() if not k.startswith("table:")}
    out: Dict[str, str] = {}
    for name, spec in entries.items():
        if not isinstance(spec, dict):
            out[name] = f"Catalog entry {name} must be a mapping (format, description, …)"
            continue
        unknown = sorted(set(spec) - _CATALOG_KEYS)
        if unknown:
            out[name] = f"Catalog entry {name}: unknown key(s) {', '.join(unknown)}"
            continue
        if spec.get("table") and f"table:{spec['table']}" in locations:
            other = locations[f"table:{spec['table']}"]
            out[name] = f"Catalog entry {name}: table {spec['table']} is already {other}; reuse it"
            continue
        if not spec.get("path"):
            continue
        path = normalize_location(spec["path"])
        clash = next(
            (
                other
                for where, other in taken_paths.items()
                if path == where or path.startswith(where + "/") or where.startswith(path + "/")
            ),
            None,
        )
        if clash:
            out[name] = (
                f"Catalog entry {name}: path {spec['path']} is where {clash} lives; reuse "
                f"{clash}, or give {name} its own path"
            )
        elif name in outputs and (
            PurePosixPath(path).is_absolute()
            or ".." in PurePosixPath(path).parts
            or re.match(r"^[a-zA-Z][\w+.-]*://", path)
        ):
            out[name] = (
                f"Catalog entry {name}: a dataset the pipeline writes needs a path inside the "
                "project (or none, for the conventional location) — not an absolute path, "
                "'..' or a URI"
            )
    return out


def _rewrite_entries(
    root: Path, ctx: ProjectContext, entries: Dict[str, Any], out: Assembled
) -> None:
    """Put a fix's corrected catalog entries in the files that hold them, layout kept."""
    from ducta.ai.yaml_edit import edit_yaml, mapping

    located = read_project(root, expand=False)
    for name, spec in entries.items():
        mine = {k: v for k, v in ctx.locations.items() if v != name}
        why = _catalog_problems({name: spec}, set(), mine).get(name)
        path = located.catalog_files.get(name)
        if why or path is None:
            out.rejected.append(why or f"Catalog entry {name}: its file cannot be found")
            continue
        rel = path.relative_to(root).as_posix()
        text = out.files.get(rel, read_text(path) or "")

        def put(doc: Any, name: str = name, spec: Any = spec) -> None:
            doc[name] = mapping(spec)

        new = edit_yaml(text, put)
        if new == text:
            continue  # returned as it was
        out.base.setdefault(rel, text_sha(read_text(path)))
        out.files[rel] = new


def datasets_written(pipeline_text: str) -> Set[str]:
    """The datasets a pipeline file's nodes write: ``outputs``, and a stream's named output."""
    try:
        doc = yaml.safe_load(pipeline_text) or {}
    except yaml.YAMLError:
        return set()
    nodes = doc.get("nodes") if isinstance(doc, dict) else None
    out: Set[str] = set()
    for spec in (nodes or {}).values() if isinstance(nodes, dict) else ():
        if not isinstance(spec, dict):
            continue
        outputs = spec.get("outputs")
        out.update(o for o in (outputs if isinstance(outputs, list) else []) if isinstance(o, str))
        stream = spec.get("stream")
        if isinstance(stream, dict) and isinstance(stream.get("output"), str):
            out.add(stream["output"])
    return out


def catalog_with(
    root: Path, entries: Dict[str, Any], pipeline: str, *, text: Optional[str] = None
) -> Tuple[str, str, Optional[str]]:
    """Where new catalog entries go, that file's full text with them, and the hash it had.

    *text* is the file as the draft already changed it, to append to instead of
    the file on disk (the hash is still the one on disk).
    """
    addition = yaml.safe_dump(entries, sort_keys=False, allow_unicode=True, width=100)
    location = catalog_location(root)
    if location.is_dir() or location.name == CATALOG_DIR:
        target = root / CATALOG_DIR / f"{pipeline.replace('/', '_')}.yaml"
    else:
        target = location
    if target.suffix not in (".yaml", ".yml"):
        raise AIConfigError(
            f"The catalog is {target.name}; drafts can only append to a YAML catalog"
        )
    rel = target.relative_to(root).as_posix()
    header = f"# Added by `ducta ai` for pipeline {pipeline}\n"
    current = read_text(target)
    body = text if text is not None else current
    if body is None:
        return rel, header + addition, None
    return rel, body.rstrip("\n") + "\n\n" + header + addition, text_sha(current)


def _pipeline_name(files: Dict[str, str]) -> Optional[str]:
    for rel in files:
        if is_pipeline_file(rel):
            return PurePosixPath(rel).stem
    return None


def find_pipeline_file(root: Path, pipeline: str) -> Path:
    if not pipeline or "/" in pipeline or "\\" in pipeline:
        raise AINotFoundError(f"No pipeline '{pipeline}' in {root / PIPELINES_DIR}")
    for suffix in (".yaml", ".yml"):
        candidate = root / PIPELINES_DIR / f"{pipeline}{suffix}"
        if candidate.is_file():
            return candidate
    path: Optional[Path]
    try:
        from ducta.setting.project.loader import read_project

        path = read_project(root).pipeline_files.get(pipeline)
    except Exception:  # noqa: BLE001 — a project that does not parse has no index
        path = None
    if path is None or not path.is_file():
        raise AINotFoundError(f"No pipeline '{pipeline}' in {root / PIPELINES_DIR}")
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise AINotFoundError(f"No pipeline '{pipeline}' in {root / PIPELINES_DIR}")
    if path.suffix not in (".yaml", ".yml"):
        raise AIConfigError(f"{path.name}: only YAML pipeline files can be fixed")
    return path


def _quality_files_of(root: Path, pipeline: str) -> Set[str]:
    """Its nodes' checks moved out of the pipeline file (``quality/pipelines/<pipeline>.*``
    and ``quality/pipelines/<pipeline>/*``), in YAML: a fix may correct them there."""
    from ducta.setting.project.reader import QUALITY_DIR, QUALITY_PIPELINES_DIR, quality_files

    base = root / QUALITY_DIR / QUALITY_PIPELINES_DIR
    out: Set[str] = set()
    for path in quality_files(root):
        parts = path.relative_to(base).parts
        owner = parts[0] if len(parts) == 2 else path.stem
        if owner == pipeline and path.suffix in (".yaml", ".yml"):
            out.add(path.relative_to(root).as_posix())
    return out


def fix_scope(root: Path, pipeline: str) -> Scope:
    """The pipeline's file, the modules its nodes run, and its nodes' quality files."""
    from ducta.ai.intent.lock import refuse_owned_pipeline

    root = Path(root).resolve()
    # Fix, extend and Sentinel's proposals all start here: an intent's pipeline
    # is changed through its intent.
    refuse_owned_pipeline(root, pipeline)
    path = find_pipeline_file(root, pipeline)
    text = path.read_text(encoding="utf-8")
    modules = {m for m in modules_run_by(root, text) if (root / m).is_file()}
    try:
        held = read_project(root, expand=False).catalog_files
    except Exception:  # noqa: BLE001 — a project that does not load: no entry to rewrite
        held = {}
    checks = _quality_files_of(root, pipeline)
    # Its own outputs' entries, in a YAML catalog file: those a fix may rewrite.
    datasets = frozenset(
        n for n in datasets_written(text) if n in held and held[n].suffix in (".yaml", ".yml")
    )
    return Scope(
        access=REWRITE,
        editable=frozenset({path.relative_to(root).as_posix(), *modules, *checks}),
        draft_kind="fix",
        pipeline=pipeline,
        datasets=datasets,
    )


def fix(
    root: Path,
    pipeline: str,
    provider: LLMProvider,
    *,
    note: str = "",
    error: str = "",
    max_attempts: Optional[int] = None,
    on_attempt: Optional[Callable[[Attempt], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Draft:
    """A draft that fixes *pipeline*: its validation problems, a run's *error*, or a *note*."""
    root = Path(root).resolve()
    scope = fix_scope(root, pipeline)
    problems = validate_files(root, {})
    current = [p for p in problems if p.get("severity") == "error" and concerns(p, scope)]
    if not current and not error.strip() and not note.strip():
        raise AIConfigError(
            f"Pipeline '{pipeline}' validates and no error or note was given: nothing to fix"
        )
    ctx = build_context(root)
    parts = [f"# Pipeline to fix: {pipeline}", "Editable files, as they are now:"]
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
    if scope.datasets:
        held = read_project(root, expand=False).catalog_files
        entries = []
        for name in sorted(scope.datasets):
            rel = held[name].relative_to(root).as_posix()
            text = read_text(held[name]) or ""
            seen.setdefault(rel, text_sha(text))
            refuse_credentials(rel, text, provider)
            spec = (yaml.safe_load(text) or {}).get(name)
            entries.append(yaml.safe_dump({name: spec}, sort_keys=False, allow_unicode=True))
        parts.append(
            "# Catalog entries this fix may change (the datasets the pipeline writes)\n"
            "```yaml\n" + "".join(entries).rstrip() + "\n```"
        )
    if current:
        parts.append(
            "# What the validator reports\n"
            + "\n".join(f"- {describe_problem(p)}" for p in current)
        )
    if error.strip():
        parts.append(
            "# The error a run of this pipeline failed with\n```\n"
            + redact(error.strip()[-6000:])
            + "\n```"
        )
    if note.strip():
        parts.append("# What the user says\n" + note.strip())
    # The files must go whole; the project context is what gives way to them.
    own = sum(len(x) + 2 for x in parts)
    if own > MAX_EDITABLE_CHARS:
        raise AIConfigError(
            f"Pipeline '{pipeline}' and its modules are too large to send whole "
            f"({own:,} characters; the limit is {MAX_EDITABLE_CHARS:,}). Split its modules "
            "or fix it by hand."
        )
    where = "\n\n" + where_code_goes(root)
    room = max(MIN_CONTEXT_CHARS, MAX_CHARS - own)
    budget = message_budget(provider.config, FIX_PROMPT)
    if budget is not None:
        room = min(room, budget - own - len(where) - 2)
        if room < MIN_CONTEXT_CHARS:
            raise too_large(provider.config, own + MIN_CONTEXT_CHARS)
    parts.insert(0, ctx.render(room) + where)
    request = note.strip() or (f"Fix pipeline {pipeline}")
    return run_loop(
        root,
        provider,
        system=FIX_PROMPT,
        first_message="\n\n".join(parts),
        scope=scope,
        request=request,
        assembler=default_assembler(root, ctx, scope),
        max_attempts=max_attempts,
        on_attempt=on_attempt,
        seen=seen,
        current=problems,
        should_stop=should_stop,
    )


#: The drafting API. Drafts, the loop, applying and revising live in
#: :mod:`ducta.ai.drafts`, :mod:`ducta.ai.loop`, :mod:`ducta.ai.apply` and
#: :mod:`ducta.ai.revise`; their public names are re-exported here, where the
#: documentation has always pointed. Ducta's own modules import them from
#: where they are defined.
__all__ = [
    "NEW",
    "Attempt",
    "Draft",
    "Scope",
    "apply_draft",
    "assemble",
    "code_folder",
    "default_assembler",
    "delete_draft",
    "fix",
    "fix_scope",
    "list_drafts",
    "load_draft",
    "parse_answer",
    "revise",
    "save_draft",
    "where_code_goes",
]
