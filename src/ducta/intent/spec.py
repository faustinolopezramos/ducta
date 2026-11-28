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

An intent: what a dataset must be, in a form a person writes and Ducta checks.

    # intents/daily_store_sales.intent.yaml
    intent: 1
    want: Net sales per store and calendar day of the sale.
    from: [raw_sales, raw_returns]
    produces: gold.sales.daily_store_sales
    grain: [store_id, sale_date]
    columns:
      store_id:   {type: string, not_null: true}
      net_amount: {type: "decimal(12,2)", min: 0, tolerance: 0.01}
    rules:
      row_count: {min: 1}
    examples:
      - name: a return subtracts from its sale day
        given: {raw_sales: [...], raw_returns: [...]}
        expect: [{store_id: s1, net_amount: 80.00}]

Only ``want`` is free text, and only a model reads it. Everything else is
checked without one (:mod:`ducta.intent.verify`).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import yaml  # type: ignore[import-untyped]

# Re-exported: the folder's name has one home, next to the other project folders.
from ducta.setting.project.reader import INTENTS_DIR as INTENTS_DIR

INTENT_SUFFIX = ".intent.yaml"
LOCK_SUFFIX = ".lock.json"
FORMAT_VERSION = 1

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
_TOP_KEYS = {
    "intent",
    "want",
    "from",
    "produces",
    "grain",
    "requires_dates",
    "columns",
    "rules",
    "examples",
    "type",
    "stream",
    "ml_stage",
}
#: What an intent can compile into: the pipeline ``type`` it is written as.
INTENT_TYPES = ("batch", "streaming", "ml")
#: The ML stages an intent compiles: deterministic ones, whose rows an example can state.
ML_STAGES = ("feature_engineering",)
#: How a streaming intent's query runs; the rest of ``stream.streaming`` is the catalog's
#: and Ducta's defaults.
_STREAM_KEYS = {"output_mode", "trigger"}
_OUTPUT_MODES = ("append", "update", "complete")
_COLUMN_KEYS = {"type", "not_null", "min", "max", "tolerance", "description"}
_EXAMPLE_KEYS = {"name", "given", "expect", "start_date", "end_date"}


@dataclass
class ColumnSpec:
    name: str
    type: Optional[str] = None
    not_null: bool = False
    min: Optional[float] = None
    max: Optional[float] = None
    tolerance: Optional[float] = None
    description: str = ""


@dataclass
class Example:
    name: str
    given: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    expect: List[Dict[str, Any]] = field(default_factory=list)
    start_date: Optional[str] = None
    end_date: Optional[str] = None


@dataclass
class Intent:
    name: str
    want: str
    #: function parameter → catalog dataset, in the order written.
    inputs: Dict[str, str]
    produces: str
    columns: Dict[str, ColumnSpec]
    examples: List[Example]
    grain: List[str] = field(default_factory=list)
    requires_dates: bool = False
    rules: Dict[str, Any] = field(default_factory=dict)
    #: ``batch``, ``streaming`` or ``ml`` (:data:`INTENT_TYPES`).
    type: str = "batch"
    #: A streaming intent's query settings (``output_mode``, ``trigger``).
    stream: Dict[str, Any] = field(default_factory=dict)
    #: An ML intent's stage (:data:`ML_STAGES`).
    ml_stage: Optional[str] = None

    @property
    def is_stream(self) -> bool:
        return self.type == "streaming"

    @property
    def source(self) -> Tuple[str, str]:
        """A streaming intent's stream: the first ``from`` entry (parameter, dataset)."""
        return next(iter(self.inputs.items()))

    @property
    def lookups(self) -> Dict[str, str]:
        """A streaming intent's static tables: every ``from`` entry after the first."""
        return dict(list(self.inputs.items())[1:]) if self.is_stream else {}

    @property
    def output_mode(self) -> str:
        return str(self.stream.get("output_mode") or "append")

    @property
    def node(self) -> str:
        """The one node (and function) the intent compiles into: its name."""
        return self.name

    @property
    def pipeline(self) -> str:
        return self.name


def intents_dir(root: Path) -> Path:
    return Path(root) / INTENTS_DIR


def intent_path(root: Path, name: str) -> Path:
    return intents_dir(root) / f"{name}{INTENT_SUFFIX}"


def lock_path(root: Path, name: str) -> Path:
    return intents_dir(root) / f"{name}{LOCK_SUFFIX}"


def list_intents(root: Path) -> List[str]:
    """The names of the project's intents, sorted."""
    folder = intents_dir(root)
    if not folder.is_dir():
        return []
    return sorted(
        p.name[: -len(INTENT_SUFFIX)]
        for p in folder.iterdir()
        if p.is_file() and p.name.endswith(INTENT_SUFFIX) and not p.name.startswith(".")
    )


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def valid_name(name: str) -> bool:
    return bool(_NAME.match(name or ""))


def _param(dataset: str, taken: Set[str]) -> str:
    """A function parameter for *dataset*: its last dotted part, made an identifier."""
    base = re.sub(r"\W", "_", dataset.split(".")[-1]) or "data"
    if base[:1].isdigit():
        base = f"d_{base}"
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}_{n}", n + 1
    return candidate


def _unknown(data: Dict[str, Any], allowed: Set[str], where: str) -> List[str]:
    extra = sorted(str(k) for k in set(data) - allowed)
    if not extra:
        return []
    return [f"{where}: unknown key(s) {', '.join(extra)} (allowed: {', '.join(sorted(allowed))})"]


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _inputs(raw: Any, problems: List[str]) -> Dict[str, str]:
    inputs: Dict[str, str] = {}
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, list) and raw:
        for ds in raw:
            if not isinstance(ds, str) or not ds:
                problems.append("`from`: each entry is a dataset name of the catalog")
                continue
            inputs[_param(ds, set(inputs))] = ds
    elif isinstance(raw, dict) and raw:
        for param, ds in raw.items():
            if not valid_name(str(param)) or not isinstance(ds, str) or not ds:
                problems.append(
                    "`from`: a mapping is {function parameter: dataset}; "
                    f"`{param}` is not a valid parameter name or has no dataset"
                )
                continue
            inputs[str(param)] = ds
    else:
        problems.append("`from` must list at least one dataset of the catalog")
    if len(set(inputs.values())) != len(inputs):
        problems.append("`from`: a dataset appears twice")
    return inputs


def _columns(raw: Any, problems: List[str]) -> Dict[str, ColumnSpec]:
    if not isinstance(raw, dict) or not raw:
        problems.append("`columns` must describe at least one output column")
        return {}
    columns: Dict[str, ColumnSpec] = {}
    for name, spec in raw.items():
        name = str(name)
        where = f"columns.{name}"
        if spec is None:
            spec = {}
        if isinstance(spec, str):
            spec = {"type": spec}
        if not isinstance(spec, dict):
            problems.append(f"{where}: a mapping such as {{type: string, not_null: true}}")
            continue
        problems += _unknown(spec, _COLUMN_KEYS, where)
        col = ColumnSpec(
            name=name,
            type=str(spec["type"]).strip() if spec.get("type") else None,
            not_null=bool(spec.get("not_null", False)),
            min=_number(spec.get("min")),
            max=_number(spec.get("max")),
            tolerance=_number(spec.get("tolerance")),
            description=str(spec.get("description") or ""),
        )
        for key in ("min", "max", "tolerance"):
            if spec.get(key) is not None and _number(spec.get(key)) is None:
                problems.append(f"{where}.{key} must be a number")
        if col.tolerance is not None and col.tolerance < 0:
            problems.append(f"{where}.tolerance cannot be negative")
        if col.min is not None and col.max is not None and col.min > col.max:
            problems.append(f"{where}: min is greater than max")
        columns[name] = col
    return columns


def _rows(raw: Any, where: str, problems: List[str]) -> List[Dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(r, dict) for r in raw):
        problems.append(f"{where} must be a list of rows ({{column: value}})")
        return []
    return [{str(k): v for k, v in r.items()} for r in raw]


def _examples(
    raw: Any, inputs: Dict[str, str], columns: Dict[str, ColumnSpec], problems: List[str]
) -> List[Example]:
    if not isinstance(raw, list) or not raw:
        problems.append("`examples` must hold at least one example (rows in, rows out)")
        return []
    datasets = set(inputs.values())
    examples: List[Example] = []
    seen: Set[str] = set()
    for i, spec in enumerate(raw, 1):
        where = f"examples[{i}]"
        if not isinstance(spec, dict):
            problems.append(f"{where}: a mapping with name, given and expect")
            continue
        problems += _unknown(spec, _EXAMPLE_KEYS, where)
        name = str(spec.get("name") or f"example {i}")
        if name in seen:
            problems.append(f"{where}: two examples are named '{name}'")
        seen.add(name)
        given_raw = spec.get("given")
        given: Dict[str, List[Dict[str, Any]]] = {}
        if not isinstance(given_raw, dict) or not given_raw:
            problems.append(f"{where} ({name}): `given` maps input datasets to their rows")
        else:
            for ds, rows in given_raw.items():
                if str(ds) not in datasets:
                    problems.append(
                        f"{where} ({name}): `given` names '{ds}', which is not in `from`"
                    )
                    continue
                given[str(ds)] = _rows(rows, f"{where}.given.{ds}", problems)
        if "expect" not in spec:
            problems.append(f"{where} ({name}): `expect` lists the output rows (`[]` for none)")
        expect = _rows(spec.get("expect"), f"{where}.expect", problems)
        for row in expect:
            extra = sorted(set(row) - set(columns))
            if extra and columns:
                problems.append(
                    f"{where} ({name}): `expect` has column(s) {', '.join(extra)} "
                    "that `columns` does not declare"
                )
                break
        examples.append(
            Example(
                name=name,
                given=given,
                expect=expect,
                start_date=str(spec["start_date"]) if spec.get("start_date") else None,
                end_date=str(spec["end_date"]) if spec.get("end_date") else None,
            )
        )
    return examples


def parse_intent(name: str, data: Any) -> Tuple[Optional[Intent], List[str]]:
    """An intent from its parsed YAML, and what is wrong with its shape."""
    problems: List[str] = []
    if not valid_name(name):
        problems.append(
            f"'{name}' cannot name an intent: use letters, digits and _ (it names the "
            "pipeline, the node and the function)"
        )
    if not isinstance(data, dict):
        return None, problems + [
            "An intent is a mapping with want, from, produces, columns and examples"
        ]
    problems += _unknown(data, _TOP_KEYS, "intent")
    version = data.get("intent", FORMAT_VERSION)
    if version != FORMAT_VERSION:
        problems.append(f"`intent: {version}` is not a format this Ducta reads (use 1)")
    want = data.get("want")
    if not isinstance(want, str) or not want.strip():
        problems.append("`want` says in words what the dataset is")
        want = ""
    inputs = _inputs(data.get("from"), problems)
    produces = data.get("produces")
    if not isinstance(produces, str) or not produces:
        problems.append("`produces` names the catalog dataset this intent writes")
        produces = ""
    if produces and produces in inputs.values():
        problems.append("`produces` cannot also be in `from`")
    columns = _columns(data.get("columns"), problems)
    grain = data.get("grain") or []
    if isinstance(grain, str):
        grain = [grain]
    if not isinstance(grain, list) or not all(isinstance(g, str) for g in grain):
        problems.append("`grain` lists the columns that identify one row")
        grain = []
    missing = [g for g in grain if columns and g not in columns]
    if missing:
        problems.append(f"`grain` names column(s) {', '.join(missing)} not in `columns`")
    rules = data.get("rules") or {}
    if not isinstance(rules, dict):
        problems.append("`rules` maps Ducta check names to their settings")
        rules = {}
    rules = {str(k): ({} if v is True else v) for k, v in rules.items()}
    problems += _rule_problems(rules)
    requires_dates = data.get("requires_dates", False)
    if not isinstance(requires_dates, bool):
        problems.append("`requires_dates` is true or false")
        requires_dates = False
    examples = _examples(data.get("examples"), inputs, columns, problems)
    kind, stream, ml_stage = _kind(data, requires_dates, examples, problems)
    if requires_dates:
        undated = [e.name for e in examples if not (e.start_date and e.end_date)]
        if undated:
            problems.append(
                "`requires_dates: true`: every example needs start_date and end_date "
                f"(missing in: {', '.join(undated)})"
            )
    if problems:
        return None, problems
    return (
        Intent(
            name=name,
            want=str(want).strip(),
            inputs=inputs,
            produces=str(produces),
            columns=columns,
            examples=examples,
            grain=[str(g) for g in grain],
            requires_dates=requires_dates,
            rules=rules,
            type=kind,
            stream=stream,
            ml_stage=ml_stage,
        ),
        [],
    )


def _kind(
    data: Dict[str, Any], requires_dates: bool, examples: List[Example], problems: List[str]
) -> Tuple[str, Dict[str, Any], Optional[str]]:
    """``(type, stream settings, ml_stage)``, and what is wrong with them."""
    kind = data.get("type", "batch")
    if kind == "hybrid":
        problems.append(
            "`type: hybrid`: a hybrid flow is two intents — a batch one producing the "
            "table, and a `type: streaming` one listing that table in `from` after its "
            "stream (it becomes a lookup). Ducta orders them from the datasets."
        )
        return "batch", {}, None
    if kind not in INTENT_TYPES:
        problems.append(f"`type` is one of {', '.join(INTENT_TYPES)} (got {kind!r})")
        return "batch", {}, None
    stream = data.get("stream")
    if stream is not None and kind != "streaming":
        problems.append("`stream` is only for `type: streaming`")
    stream = stream if isinstance(stream, dict) else {}
    if data.get("stream") is not None and not isinstance(data.get("stream"), dict):
        problems.append("`stream` is a mapping: {output_mode: append, trigger: {...}}")
    if kind == "streaming":
        problems += _unknown(stream, _STREAM_KEYS, "stream")
        mode = stream.get("output_mode", "append")
        if mode not in _OUTPUT_MODES:
            problems.append(f"stream.output_mode is one of {', '.join(_OUTPUT_MODES)}")
        trigger = stream.get("trigger")
        if trigger is not None and not isinstance(trigger, dict):
            problems.append(
                "stream.trigger is a mapping, e.g. {type: processing_time, interval: 10 seconds}"
            )
        if requires_dates:
            problems.append("a streaming intent has no run window: drop `requires_dates`")
        dated = [e.name for e in examples if e.start_date or e.end_date]
        if dated:
            problems.append(
                "a streaming intent's examples take no start_date/end_date "
                f"(in: {', '.join(dated)})"
            )
    ml_stage = data.get("ml_stage")
    if ml_stage is not None and kind != "ml":
        problems.append("`ml_stage` is only for `type: ml`")
    if kind == "ml":
        ml_stage = ml_stage or "feature_engineering"
        if ml_stage not in ML_STAGES:
            problems.append(
                f"`ml_stage: {ml_stage}`: an intent compiles {', '.join(ML_STAGES)} only — "
                "its rows can be stated in examples. Training and evaluation depend on "
                "the model: write those nodes yourself (see the MLOps docs)."
            )
    return str(kind), dict(stream), (str(ml_stage) if kind == "ml" else None)


def _rule_problems(rules: Dict[str, Any]) -> List[str]:
    from ducta.check import QUALITY_CHECKS_REGISTRY

    problems: List[str] = []
    for name, cfg in rules.items():
        if not isinstance(cfg, dict):
            problems.append(f"rules.{name} must be a mapping of the check's settings (or true)")
            continue
        kind = cfg.get("type") or name
        if kind not in QUALITY_CHECKS_REGISTRY:
            known = ", ".join(sorted(QUALITY_CHECKS_REGISTRY))
            problems.append(f"rules.{name}: '{kind}' is not a Ducta check (known: {known})")
    return problems


def intent_type_of(root: Path, name: str) -> str:
    """The ``type`` intent *name* declares (``batch`` when it says none or cannot be read)."""
    try:
        data = yaml.safe_load(intent_path(root, name).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return "batch"
    kind = data.get("type") if isinstance(data, dict) else None
    return str(kind) if kind in INTENT_TYPES else "batch"


def intent_producers(root: Path) -> Dict[str, str]:
    """Dataset → the intent that produces it, read from each intent file's ``produces``."""
    out: Dict[str, str] = {}
    for name in list_intents(root):
        try:
            data = yaml.safe_load(intent_path(root, name).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        produced = data.get("produces") if isinstance(data, dict) else None
        if isinstance(produced, str) and produced:
            out.setdefault(produced, name)
    return out


def load_intent(root: Path, name: str) -> Tuple[Optional[Intent], List[str], Optional[str]]:
    """The intent *name* of the project at *root*: ``(intent, problems, file text)``."""
    path = intent_path(root, name)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, [f"No intent '{name}': {path.relative_to(root)} does not exist"], None
    except (OSError, UnicodeDecodeError) as e:
        return None, [f"Cannot read {path.relative_to(root)}: {e}"], None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return None, [f"{path.relative_to(root)} is not valid YAML: {e}"], text
    intent, problems = parse_intent(name, data)
    return intent, problems, text


def project_problems(root: Path, intent: Intent, also_in_catalog: Sequence[str] = ()) -> List[str]:
    """What the project says against *intent*: datasets it names, the pipeline it takes.

    *also_in_catalog*: datasets a draft adds to the catalog with the intent.
    """
    from ducta.setting.project.reader import read_project

    problems: List[str] = []
    located = read_project(Path(root), expand=False)
    catalog = {**(located.catalog or {}), **{name: {} for name in also_in_catalog}}
    for ds in intent.inputs.values():
        if ds not in catalog:
            problems.append(f"`from`: '{ds}' is not in the catalog")
    if intent.produces not in catalog:
        problems.append(
            f"`produces`: '{intent.produces}' is not in the catalog; declare it there first "
            "(its format and location are the catalog's, not the intent's)"
        )
    for pname, pipe in (located.pipelines or {}).items():
        if pname == intent.pipeline:
            continue
        for nname, node in ((pipe or {}).get("nodes") or {}).items():
            outs = list((node or {}).get("outputs") or [])
            stream = (node or {}).get("stream") if isinstance(node, dict) else None
            if isinstance(stream, dict) and isinstance(stream.get("output"), str):
                outs.append(stream["output"])  # a stream writing it by name
            if intent.produces in outs:
                problems.append(
                    f"'{intent.produces}' is already written by {pname}.{nname}; "
                    "an intent produces a dataset nobody else writes"
                )
    return problems


NEW_TEMPLATE = """\
# The intent of one dataset: what it must be, not how to compute it.
# `ducta-ai compile {name}` asks a model for the code once; Ducta then proves the
# code against the columns, rules and examples below. Only `want` is free text.
intent: 1
want: >
  Describe the dataset in words: what one row is, which rows count, and any
  rule that is not obvious from the columns.
# type: batch                # or streaming (the first `from` is the stream, the
                             # others are tables it looks up), or ml (features)
from: [{source}]             # input datasets of the catalog
produces: {produces}         # a catalog dataset nobody else writes
grain: []                    # the columns that identify one row
requires_dates: false        # true: the code gets start_date / end_date

columns:                     # every output column
  id: {{type: string, not_null: true}}
  # amount: {{type: "decimal(12,2)", min: 0, tolerance: 0.01}}

rules: {{}}                    # Ducta checks, same syntax as a node's quality.checks
  # row_count: {{min: 1}}

examples:                    # rows in → the exact rows out (order does not count)
  - name: describe the case
    given:
      {source}: []
    expect: []
"""
