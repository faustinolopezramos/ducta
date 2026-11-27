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

``ducta ai new``: a description into an intent, drafted by a model.

The model writes the intent (``intents/<name>.intent.yaml``): what the dataset
must be, with examples. It writes no code. Ducta checks the draft without a
model: the intent's shape (:func:`~ducta.ai.intent.spec.parse_intent`), that
its inputs are in the catalog, that the examples' input rows use the inputs'
real columns, and that the name is free. The output, when new, gets a catalog
entry with its description only (where it lives is the catalog defaults').

The examples are the contract and a model proposed them: the person checks
them before ``ducta compile`` writes code against them. A draft of this kind
(``intent_spec``) is applied like any other (``ducta ai apply``).
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml  # type: ignore[import-untyped]

from ducta.ai.drafts import Attempt, Draft, read_text, text_sha
from ducta.ai.errors import AIConfigError
from ducta.ai.intent.spec import (
    INTENT_SUFFIX,
    INTENTS_DIR,
    intent_path,
    parse_intent,
    project_problems,
    valid_name,
)
from ducta.ai.loop import LISTED, Assembled, ParsedAnswer, Scope, run_loop
from ducta.ai.providers import LLMProvider

KIND = "intent_spec"

SPEC_PROMPT = """\
You write ONE intent for Ducta: a precise description of ONE dataset, with \
examples of input rows and the exact output rows they must give. You do NOT \
write code: a later step compiles the intent into code and proves it against \
your examples, so the examples must be right.

Answer with ONE fenced block, then at most three short lines:
```yaml file=intents/<name>.intent.yaml
intent: 1
want: >
  What one row is, which rows count, and every rule of the request in words.
from: [<input dataset>, ...]
produces: <output dataset>
grain: [<columns that identify one row>]
columns:
  <column>: {type: string, not_null: true}
  <column>: {type: double, min: 0, tolerance: 0.01}
rules:
  row_count: {min: 1}
examples:
  - name: <what this example shows>
    given:
      <input dataset>:
        - {<input column>: <value>, ...}
    expect:
      - {<column>: <value>, ...}
```
Rules:
- <name>: snake_case letters, digits and _; it names the pipeline and its \
function. Not a name listed under "Names already taken".
- `from`: ONLY datasets listed under "Datasets you may read", spelt exactly.
- `produces`: a NEW dataset name `<layer>.<schema>.<table>` (e.g. gold.sales.daily_totals). \
Then add a second block with its description only:
```yaml catalog
<output dataset>:
  description: <one line>
```
- `columns`: EVERY output column, each with a type: string, bigint, double, \
boolean, date, timestamp or decimal(p,s). Add not_null/min/max only when the \
request implies them.
- `examples`: two or three. `given` rows use ONLY the input's columns listed \
for it (a subset is fine). `expect` holds the EXACT output rows, every \
column declared. Cover each rule of the request: a row that is filtered out, \
a group that adds up, an edge case. `expect: []` means no row.
- `requires_dates: true` only when the request is about a date range of each \
run; then every example also has start_date and end_date ('YYYY-MM-DD').
- `rules` is optional: Ducta check names (row_count, null_rate, range, \
duplicates...). Never write credentials.
- `type` is optional (batch). `type: streaming` when the request is about a \
stream or events as they arrive: the FIRST `from` dataset is the stream, the \
others are tables it looks up; no requires_dates, no dates in examples; \
prefer row-by-row rules (filter, clean, enrich): an aggregation must be over a \
time window with a watermark, and only closed windows are emitted. \
`type: ml` when the request builds features for a model (deterministic \
feature engineering only, never training).
"""

AGAIN_SPEC = "answer again with the complete intent block (and the catalog block if needed)."

#: Header of a drafted intent: a person reads this before compiling it.
_HEADER = (
    "# Drafted by `ducta ai new` from: {request}\n"
    "# The examples are the contract and a model proposed them: check every row,\n"
    "# then `ducta compile {name}`.\n"
)


# ── what the model is told ──────────────────────────────────────────────────

_PANDAS = {"int64": "bigint", "int32": "int", "float64": "double", "object": "string"}


def _spark_type(raw: str) -> str:
    """A pandas/Arrow type name as the intent writes types."""
    raw = raw.lower()
    if raw in _PANDAS:
        return _PANDAS[raw]
    for prefix, name in (
        ("timestamp", "timestamp"),
        ("datetime", "timestamp"),
        ("date", "date"),
        ("decimal", raw),
        ("bool", "boolean"),
        ("int", "bigint"),
        ("float", "double"),
        ("double", "double"),
        ("string", "string"),
        ("large_string", "string"),
    ):
        if raw.startswith(prefix):
            return name
    return raw


def input_columns(root: Path, dataset: str, env: str = "dev") -> Optional[Dict[str, str]]:
    """The columns of *dataset* as it is on disk here (name → type), or ``None``.

    Read without Spark (the file's header, or the Parquet schema): only names and
    types, never rows. ``None`` when it is not materialized here or not a local
    csv/json/parquet; the catalog's declared ``schema`` is used then, if any.
    """
    try:
        from ducta.runs.dataset_preview import dataset_location, read_frame

        path, fmt = dataset_location(Path(root), env, dataset)
        _df, columns, _total = read_frame(path, fmt, limit=1)
    except Exception:  # noqa: BLE001 — a hint for the model and a check; never a failure
        return None
    return {str(c["name"]): _spark_type(str(c["type"])) for c in columns}


def _default_format(root: Path, dataset: str) -> Optional[str]:
    """``parquet`` when no ``defaults.catalog`` pattern gives *dataset* a format, else ``None``.

    Where and how the new output is stored is Ducta's to say, not the model's:
    the project's defaults when they cover it, Parquet at the conventional
    location otherwise.
    """
    import fnmatch

    from ducta.setting.project.reader import read_project

    project = read_project(Path(root), expand=False).project or {}
    defaults = project.get("defaults") if isinstance(project, dict) else None
    patterns = (defaults or {}).get("catalog") if isinstance(defaults, dict) else None
    for pattern, keys in (patterns or {}).items() if isinstance(patterns, dict) else []:
        if isinstance(keys, dict) and keys.get("format") and fnmatch.fnmatchcase(dataset, pattern):
            return None
    return "parquet"


def _catalog(root: Path) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """The catalog's datasets (name → entry as read) and who writes each one."""
    from ducta.setting.project.reader import read_project

    located = read_project(Path(root), expand=False)
    writers: Dict[str, str] = {}
    for pname, pipe in (located.pipelines or {}).items():
        for nname, node in ((pipe or {}).get("nodes") or {}).items():
            for out in (node or {}).get("outputs") or []:
                writers.setdefault(str(out), f"{pname}.{nname}")
    catalog = {str(k): (v if isinstance(v, dict) else {}) for k, v in located.catalog.items()}
    return catalog, writers


def _declared_columns(entry: Dict[str, Any]) -> Optional[Dict[str, str]]:
    schema = entry.get("schema")
    if isinstance(schema, dict) and schema:
        return {str(k): str(v) for k, v in schema.items()}
    return None


def readable_datasets(root: Path, env: str = "dev") -> Dict[str, Optional[Dict[str, str]]]:
    """Every catalog dataset an intent may read, with its columns when known."""
    catalog, _writers = _catalog(root)
    out: Dict[str, Optional[Dict[str, str]]] = {}
    for name, entry in sorted(catalog.items()):
        out[name] = input_columns(root, name, env) or _declared_columns(entry)
    return out


def taken_names(root: Path) -> List[str]:
    """Intent and pipeline names already in the project: a new intent needs another."""
    from ducta.ai.intent.spec import list_intents

    names = set(list_intents(Path(root)))
    pipelines = Path(root) / "pipelines"
    if pipelines.is_dir():
        names |= {p.stem for p in pipelines.glob("*.y*ml")}
    return sorted(names)


def first_message(root: Path, request: str, env: str = "dev") -> str:
    """The request, the datasets it may read (with their columns), the names taken."""
    catalog, writers = _catalog(root)
    columns = readable_datasets(root, env)
    lines = ["# Datasets you may read"]
    for name, entry in sorted(catalog.items()):
        desc = str(entry.get("description") or "").strip().replace("\n", " ")
        source = f"written by {writers[name]}" if name in writers else "source data"
        lines.append(f"- {name} ({source}){': ' + desc if desc else ''}")
        cols = columns.get(name)
        lines.append(
            "  columns: " + ", ".join(f"{c} {t}" for c, t in cols.items())
            if cols
            else "  columns: unknown here (use the names the request gives)"
        )
    taken = taken_names(root)
    parts = ["\n".join(lines)]
    if taken:
        parts.append("# Names already taken\n" + ", ".join(taken))
    parts.append(f"# Request\n{request.strip()}")
    return "\n\n".join(parts)


# ── what Ducta checks ───────────────────────────────────────────────────────


def _intent_block(answer: ParsedAnswer) -> Tuple[Optional[str], Optional[str], List[str]]:
    """``(relative path, text, problems)`` of the answer's intent block."""
    problems: List[str] = []
    found = [
        (rel, text)
        for rel, text in answer.files.items()
        if rel.startswith(f"{INTENTS_DIR}/") and rel.endswith(INTENT_SUFFIX)
    ]
    others = [rel for rel in answer.files if rel not in dict(found)]
    if others:
        problems.append(
            f"Write only the intent (and a ```yaml catalog block): leave out {', '.join(others)}"
        )
    if len(found) > 1:
        problems.append("Write ONE intent: one ```yaml file=intents/<name>.intent.yaml block")
        return None, None, problems
    if found:
        return found[0][0], found[0][1], problems
    problems.append("The answer has no ```yaml file=intents/<name>.intent.yaml block")
    return None, None, problems


def _given_column_problems(intent: Any, columns: Dict[str, Optional[Dict[str, str]]]) -> List[str]:
    out: List[str] = []
    for example in intent.examples:
        for ds, rows in example.given.items():
            known = columns.get(ds)
            if not known:
                continue
            extra = sorted({c for row in rows for c in row} - set(known))
            if extra:
                out.append(
                    f"Example '{example.name}': {', '.join(extra)} "
                    f"{'is not a column' if len(extra) == 1 else 'are not columns'} of {ds} "
                    f"(its columns: {', '.join(known)})"
                )
    return out


def _catalog_entry(
    answer: ParsedAnswer, produces: str, catalog: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    """The new output's catalog entry from the answer's catalog block, if it needs one."""
    if produces in catalog:
        return {}, []
    if not answer.catalog:
        return {}, [
            f"`produces` '{produces}' is new: add a ```yaml catalog block with " "its description"
        ]
    try:
        entries = yaml.safe_load(answer.catalog)
    except yaml.YAMLError as e:
        return {}, [f"The catalog block is not valid YAML: {e}"]
    if not isinstance(entries, dict):
        return {}, ["The catalog block maps the output dataset to {description: ...}"]
    problems = [
        f"The catalog block may only declare '{produces}' (not {name})"
        for name in entries
        if name != produces
    ]
    entry = entries.get(produces)
    if not isinstance(entry, dict) or not str(entry.get("description") or "").strip():
        problems.append(f"The catalog block gives '{produces}' a description")
        return {}, problems
    extra = sorted(set(entry) - {"description"})
    if extra:
        problems.append(
            f"'{produces}' in the catalog block: only `description` (its format and "
            f"location come from the catalog defaults; leave out {', '.join(extra)})"
        )
    if len(produces.split(".")) != 3:
        problems.append(f"'{produces}': a new dataset is named <layer>.<schema>.<table>")
    return {produces: {"description": str(entry["description"]).strip()}}, problems


def _with_format(root: Path, entry: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for name, spec in entry.items():
        fmt = _default_format(root, name)
        out[name] = {**({"format": fmt} if fmt else {}), **spec}
    return out


def spec_assembler(
    root: Path, request: str, env: str = "dev"
) -> Callable[[ParsedAnswer], Assembled]:
    from ducta.ai.builder import catalog_with
    from ducta.setting.project.files import load_yaml

    root = Path(root)
    catalog, _writers = _catalog(root)
    columns = readable_datasets(root, env)
    taken = set(taken_names(root))

    def assemble(answer: ParsedAnswer) -> Assembled:
        out = Assembled()
        rel, text, problems = _intent_block(answer)
        out.rejected += problems
        if rel is None or text is None:
            return out
        name = PurePosixPath(rel).name[: -len(INTENT_SUFFIX)]
        if not valid_name(name):
            out.rejected.append(f"'{name}' cannot name an intent: use letters, digits and _")
            return out
        if name in taken:
            out.rejected.append(f"'{name}' is taken (an intent or pipeline): choose another name")
            return out
        # The intent is kept even when it has problems (the draft is then not ok):
        # a person may write it anyway (--force) and finish it by hand.
        out.files = {rel: text if text.lstrip().startswith("#") else _header(request, name) + text}
        out.base = {rel: text_sha(read_text(root / rel))}
        try:
            data = load_yaml(text)
        except yaml.YAMLError as e:
            out.rejected.append(f"{rel} is not valid YAML: {e}")
            return out
        intent, problems = parse_intent(name, data)
        if intent is None:
            out.rejected += problems
            return out
        entry, problems = _catalog_entry(answer, intent.produces, catalog)
        out.rejected += problems
        if problems:
            entry = {}
        out.rejected += project_problems(root, intent, also_in_catalog=list(entry))
        out.rejected += _given_column_problems(intent, columns)
        if entry:
            crel, ctext, cbase = catalog_with(root, _with_format(root, entry), name)
            out.files[crel] = ctext
            out.base[crel] = cbase
            out.new_datasets = list(entry)
        return out

    return assemble


def _header(request: str, name: str) -> str:
    one_line = " ".join(request.split())
    if len(one_line) > 100:
        one_line = one_line[:97] + "..."
    return _HEADER.format(request=one_line, name=name)


def drafted_name(draft: Draft) -> Optional[str]:
    """The intent a draft of this kind writes, read from its files."""
    for rel in draft.files:
        if rel.startswith(f"{INTENTS_DIR}/") and rel.endswith(INTENT_SUFFIX):
            return PurePosixPath(rel).name[: -len(INTENT_SUFFIX)]
    return None


def _named(draft: Draft) -> Draft:
    name = drafted_name(draft)
    if name:
        draft.target = draft.pipeline = name
    return draft


# ── the draft ───────────────────────────────────────────────────────────────

#: Before the answer names the intent, the scope lists nothing: the assembler
#: alone decides what an answer may write (one intent file, one catalog entry).
_ASKING = Scope(access=LISTED, editable=frozenset(), draft_kind=KIND)


def spec_scope(root: Path, draft: Draft) -> Scope:
    """What applying a drafted intent may write: its intent file and the catalog file
    its new output's entry went to. Worked out from the project and the draft."""
    from ducta.ai.builder import catalog_with

    name = draft.target or drafted_name(draft) or ""
    if not valid_name(name):
        raise AIConfigError(f"Draft {draft.id} names no intent")
    editable = {intent_path(Path(root), name).relative_to(root).as_posix()}
    if draft.new_datasets:
        crel, _text, _base = catalog_with(Path(root), {"_": {}}, name)
        editable.add(crel)
    return Scope(access=LISTED, editable=frozenset(editable), draft_kind=KIND, target=name)


def draft_intent(
    root: Path,
    request: str,
    provider: LLMProvider,
    *,
    env: str = "dev",
    max_attempts: Optional[int] = None,
    on_attempt: Optional[Callable[[Attempt], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Draft:
    """A draft of the intent *request* describes, checked by Ducta attempt by attempt."""
    root = Path(root).resolve()
    if not request.strip():
        raise AIConfigError("Describe the dataset to build")
    draft = run_loop(
        root,
        provider,
        system=SPEC_PROMPT,
        first_message=first_message(root, request, env),
        scope=_ASKING,
        request=request.strip(),
        assembler=spec_assembler(root, request, env),
        max_attempts=max_attempts,
        on_attempt=on_attempt,
        should_stop=should_stop,
        again=AGAIN_SPEC,
    )
    draft.env = env
    return _named(draft)


def spec_setup(
    root: Path, draft: Draft
) -> Tuple[Scope, str, Callable[[ParsedAnswer], Assembled], str]:
    """What :func:`ducta.ai.revise.revise` needs to continue a drafted intent."""
    env = draft.env or "dev"
    return _ASKING, SPEC_PROMPT, spec_assembler(Path(root), draft.request, env), AGAIN_SPEC


def finish_revision(root: Path, revised: Draft, assembler: Any) -> Draft:
    return _named(revised)


def next_step(draft: Draft) -> str:
    """What a person does once a drafted intent is written."""
    name = draft.target or drafted_name(draft) or "<name>"
    return (
        f"Check the examples in {INTENTS_DIR}/{name}{INTENT_SUFFIX} (they are the contract), "
        f"then: ducta compile {name}"
    )
