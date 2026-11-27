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

Proving compiled code against its intent, with no model.

Four steps, each on the code as it is on disk:

1. static: the project validates, the pipeline passes preflight, the function
   exists and is not a stub;
2. examples: each example's rows go through the function on tiny in-memory
   DataFrames, and the rows out must be exactly the ones expected (order does
   not count; a column's ``tolerance`` bounds a numeric difference);
3. types: the output has the declared columns with the declared types;
4. rules: on a sample of the real inputs (when they exist here), the checks the
   intent implies plus its own ``rules`` — except the clock-bound ones, which
   only a real run can judge.

:func:`verify_project` runs them in this process; :func:`run_verify` runs them
in a child process over a scratch copy of the project with draft files written
in, so code nobody has accepted yet never runs inside the CLI or the server.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ducta import state
from ducta.ai.intent.render import (
    code_folder,
    compile_time_checks,
    is_stub,
    module_rel,
    pipeline_rel,
)
from ducta.ai.intent.spec import Intent, load_intent, project_problems

DEFAULT_SAMPLE_ROWS = 5000
#: Printed before the JSON result by the child, so logs on stdout cannot be mistaken for it.
RESULT_MARK = "DUCTA_INTENT_VERIFY "
_FLOAT_EPSILON = 1e-9
_MAX_ROWS_SHOWN = 5
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass
class ExampleResult:
    name: str
    ok: bool
    problem: str = ""
    missing: List[Dict[str, Any]] = field(default_factory=list)
    unexpected: List[Dict[str, Any]] = field(default_factory=list)
    rows_out: int = 0


@dataclass
class RuleResult:
    check: str
    passed: bool
    severity: str
    message: str = ""


@dataclass
class VerifyResult:
    intent: str
    ok: bool = False
    static_errors: List[str] = field(default_factory=list)
    examples: List[ExampleResult] = field(default_factory=list)
    type_problems: List[str] = field(default_factory=list)
    #: ``checked`` | ``skipped`` | ``failed`` (the sample could not be computed).
    sample_status: str = "skipped"
    sample_reason: str = ""
    sample_rows_in: Dict[str, int] = field(default_factory=dict)
    sample_rows_out: Optional[int] = None
    #: The run window the sample was read and computed with (``requires_dates``).
    sample_window: Optional[Dict[str, str]] = None
    rules: List[RuleResult] = field(default_factory=list)
    runtime_only: List[str] = field(default_factory=list)
    columns_covered: List[str] = field(default_factory=list)
    columns_uncovered: List[str] = field(default_factory=list)
    observed_schemas: Dict[str, Dict[str, str]] = field(default_factory=dict)
    seconds: Dict[str, float] = field(default_factory=dict)

    @property
    def examples_passed(self) -> int:
        return sum(1 for e in self.examples if e.ok)

    @property
    def rule_errors(self) -> List[RuleResult]:
        return [r for r in self.rules if not r.passed and r.severity == "error"]

    def decide(self) -> "VerifyResult":
        self.ok = (
            not self.static_errors
            and bool(self.examples)
            and all(e.ok for e in self.examples)
            and not self.type_problems
            and not self.rule_errors
            and self.sample_status != "failed"
        )
        return self

    def summary(self) -> Dict[str, Any]:
        """What a lock and a certificate keep of this result."""
        return {
            "ok": self.ok,
            "examples": f"{self.examples_passed}/{len(self.examples)}",
            "rules": [r.check for r in self.rules if r.passed or r.severity != "error"],
            "rules_failed": [r.check for r in self.rule_errors],
            "runtime_only": list(self.runtime_only),
            "sample": self.sample_status,
            "sample_rows": sum(self.sample_rows_in.values()) if self.sample_rows_in else 0,
            "columns_covered": f"{len(self.columns_covered)}/"
            f"{len(self.columns_covered) + len(self.columns_uncovered)}",
        }

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["examples_passed"] = self.examples_passed
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VerifyResult":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        values = {k: v for k, v in data.items() if k in known}
        values["examples"] = [ExampleResult(**e) for e in data.get("examples") or []]
        values["rules"] = [RuleResult(**r) for r in data.get("rules") or []]
        return cls(**values)


# ── values ──────────────────────────────────────────────────────────────────


def normalize(value: Any) -> Any:
    """One comparable form for a value from YAML or from Spark."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        text = value.replace(tzinfo=None).isoformat(sep=" ")
        return text[:-7] if text.endswith(".000000") else text
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        stripped = value.strip()
        if _TIMESTAMP.match(stripped):
            try:
                return normalize(datetime.fromisoformat(stripped.replace("T", " ")))
            except ValueError:
                return value
        return value
    if isinstance(value, float) and math.isnan(value):
        return "NaN"
    return value


def _same(expected: Any, actual: Any, tolerance: Optional[float]) -> bool:
    e, a = normalize(expected), normalize(actual)
    numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (e, a))
    if numbers:
        limit = tolerance if tolerance is not None else _FLOAT_EPSILON
        return abs(float(e) - float(a)) <= limit
    return bool(e == a)


def match_rows(
    expected: List[Dict[str, Any]],
    actual: List[Dict[str, Any]],
    tolerances: Dict[str, Optional[float]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``(expected rows not found, actual rows not expected)``; order does not count.

    Only the columns an expected row names are compared, so an example can
    state the columns it is about.
    """
    remaining = list(actual)
    missing: List[Dict[str, Any]] = []
    for row in expected:
        hit = next(
            (
                i
                for i, got in enumerate(remaining)
                if all(_same(v, got.get(k), tolerances.get(k)) for k, v in row.items())
            ),
            None,
        )
        if hit is None:
            missing.append(row)
        else:
            remaining.pop(hit)
    return missing, remaining


def _shown(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: normalize(v) for k, v in r.items()} for r in rows[:_MAX_ROWS_SHOWN]]


# ── Spark ───────────────────────────────────────────────────────────────────


def _type_of(values: List[Any]) -> str:
    seen = [v for v in values if v is not None]
    if not seen:
        return "string"
    if all(isinstance(v, bool) for v in seen):
        return "boolean"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in seen):
        return "bigint"
    if all(isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) for v in seen):
        return "double"
    if all(isinstance(v, datetime) for v in seen):
        return "timestamp"
    if all(isinstance(v, date) and not isinstance(v, datetime) for v in seen):
        return "date"
    return "string"


def _as_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def example_schemas(
    intent: Intent, observed: Dict[str, Dict[str, str]]
) -> Dict[str, List[Tuple[str, str]]]:
    """Per input dataset: its columns and Spark types for the example rows.

    The real input's schema wins (examples then look like the data the code
    will meet); a column only the examples name gets a type from its values.
    """
    out: Dict[str, List[Tuple[str, str]]] = {}
    for ds in intent.inputs.values():
        values: Dict[str, List[Any]] = {}
        for ex in intent.examples:
            for row in ex.given.get(ds, []):
                for col, v in row.items():
                    values.setdefault(col, []).append(v)
        real = observed.get(ds) or {}
        cols: List[Tuple[str, str]] = list(real.items())
        for col, vals in values.items():
            if col not in real:
                cols.append((col, _type_of(vals)))
        out[ds] = cols
    return out


def build_frame(spark: Any, columns: List[Tuple[str, str]], rows: List[Dict[str, Any]]) -> Any:
    """A DataFrame of *rows* with *columns* (name, Spark type); a missing value is null."""
    from pyspark.sql import functions as F
    from pyspark.sql.types import StringType, StructField, StructType

    if not columns:
        columns = [(c, "string") for c in dict.fromkeys(k for r in rows for k in r)]
    names = [c for c, _ in columns]
    schema = StructType([StructField(c, StringType(), True) for c in names])
    data = [tuple(_as_text(r.get(c)) for c in names) for r in rows]
    frame = spark.createDataFrame(data, schema)
    return frame.select(*[F.col(f"`{c}`").cast(t).alias(c) for c, t in columns])


def simple_type(spark: Any, declared: str) -> str:
    """``long`` → ``bigint``, ``decimal(12, 2)`` → ``decimal(12,2)``: Spark's own spelling."""
    from pyspark.sql.types import _parse_datatype_string  # type: ignore[attr-defined]

    return _parse_datatype_string(declared).simpleString()


def _rows_of(result: Any) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    if hasattr(result, "collect") and hasattr(result, "schema"):
        schema = {f.name: f.dataType.simpleString() for f in result.schema.fields}
        return [r.asDict(recursive=True) for r in result.collect()], schema
    if hasattr(result, "to_dict") and hasattr(result, "dtypes"):
        return list(result.to_dict(orient="records")), {
            str(c): str(t) for c, t in result.dtypes.items()
        }
    raise TypeError(f"the function returned {type(result).__name__}, not a DataFrame")


# ── the steps ───────────────────────────────────────────────────────────────


def _static(
    root: Path, intent: Intent, env: str
) -> Tuple[List[str], Any, Optional[Dict[str, Any]]]:
    from ducta.setting.project.context import load_project_context

    errors = project_problems(root, intent)
    folder = code_folder(root)
    module = root / module_rel(folder, intent)
    if not (root / pipeline_rel(intent)).is_file():
        errors.append(f"{pipeline_rel(intent)} does not exist: compile the intent first")
    if not module.is_file():
        errors.append(f"{module_rel(folder, intent)} does not exist: compile the intent first")
    elif is_stub(module.read_text(encoding="utf-8")):
        errors.append(f"{intent.node}() in {module_rel(folder, intent)} is still a stub")
    if errors:
        return errors, None, None
    try:
        _, ctx = load_project_context(root, env, chdir=True)
    except Exception as e:  # noqa: BLE001 — a config error is a static failure, reported
        return [f"The project does not load: {e}"], None, None
    node = (getattr(ctx, "nodes_config", {}) or {}).get(intent.node)
    if not node:
        return [f"Pipeline {intent.pipeline} has no node '{intent.node}'"], ctx, None
    try:
        from ducta.core.preflight import validate_pipeline

        report = validate_pipeline(ctx, intent.pipeline)
        errors += [f"preflight: {e}" for e in report.errors]
    except Exception as e:  # noqa: BLE001
        errors.append(f"preflight could not run: {e}")
    if intent.is_stream:
        # What `ducta stream plan` refuses (a sink that cannot take the output mode,
        # a transform the module does not register) would stop the query at start.
        try:
            from ducta.stream.plan import plan_pipeline

            errors += [f"stream plan: {e}" for e in plan_pipeline(ctx, intent.pipeline).errors]
        except Exception as e:  # noqa: BLE001
            errors.append(f"stream plan could not run: {e}")
    return errors, ctx, node


def _load_function(root: Path, ctx: Any, node: Dict[str, Any]) -> Any:
    from ducta.core.import_security import SecureModuleImporter
    from ducta.core.settings import CoreSettings

    importer = SecureModuleImporter(
        allowed_prefixes=getattr(ctx, "allowed_module_prefixes", None),
        additional_search_paths=[root, root / "src", root / "lib"],
        strict_mode=CoreSettings.from_context(ctx).strict_module_import,
    )
    return importer.get_function_from_module(node["module"], node["function"])


def _load_transform(root: Path, ctx: Any, intent: Intent) -> Any:
    """A streaming intent's transform, from the module its pipeline names."""
    from ducta.ai.intent.render import module_path

    module = module_path(code_folder(root), intent)
    return _load_function(root, ctx, {"module": module, "function": intent.node})


def _call(fn: Any, intent: Intent, node: Dict[str, Any], frames: List[Any], ex: Any) -> Any:
    from ducta.core.commands import NodeCommand

    raw = node.get("input")
    names = list(raw) if isinstance(raw, dict) else None
    return NodeCommand(
        fn,
        frames,
        getattr(ex, "start_date", None),
        getattr(ex, "end_date", None),
        intent.node,
        node_config=node,
        input_names=names,
    ).execute()


@dataclass
class Window:
    """The run window a sample is read and computed with."""

    start_date: Optional[str] = None
    end_date: Optional[str] = None

    @property
    def complete(self) -> bool:
        return bool(self.start_date and self.end_date)


def sample_window(
    intent: Intent, start_date: Optional[str] = None, end_date: Optional[str] = None
) -> Window:
    """The window given, else the one the examples span (earliest start, latest end)."""
    starts = [e.start_date for e in intent.examples if e.start_date]
    ends = [e.end_date for e in intent.examples if e.end_date]
    return Window(
        start_date or (min(starts) if starts else None),
        end_date or (max(ends) if ends else None),
    )


def _observe_inputs(
    ctx: Any, intent: Intent, node: Dict[str, Any], rows: int, window: Window
) -> Tuple[Optional[List[Any]], str]:
    """The sampled real inputs, in ``from`` order, or why there are none here."""
    from ducta.gate.input import InputLoader

    setattr(ctx, "sample_rows", rows)
    try:
        frames = InputLoader(ctx).load_inputs(node, intent.node, window.start_date, window.end_date)
    except Exception as e:  # noqa: BLE001 — no local data is a skip, not a failure
        return None, f"the inputs cannot be read here ({type(e).__name__}: {str(e)[:200]})"
    finally:
        setattr(ctx, "sample_rows", None)
    if len(frames) != len(intent.inputs):
        return None, "the inputs cannot be read here"
    return frames, ""


#: Spark's names for the types and PySpark's classes: ``bigint`` is ``LongType``,
#: not ``IntegerType`` (a model's usual mistake), so the feedback names both.
_PYSPARK_TYPES = {
    "bigint": "LongType()",
    "int": "IntegerType()",
    "smallint": "ShortType()",
    "tinyint": "ByteType()",
    "double": "DoubleType()",
    "float": "FloatType()",
    "string": "StringType()",
    "boolean": "BooleanType()",
    "date": "DateType()",
    "timestamp": "TimestampType()",
}


def _pyspark_type(simple: str) -> str:
    """``bigint`` → ``pyspark.sql.types.LongType()``; ``decimal(12,2)`` → ``DecimalType(12, 2)``."""
    decimal = re.match(r"decimal\((\d+),(\d+)\)$", simple)
    name = (
        f"DecimalType({decimal.group(1)}, {decimal.group(2)})"
        if decimal
        else _PYSPARK_TYPES.get(simple, simple)
    )
    return f"pyspark.sql.types.{name}"


def _type_problems(spark: Any, intent: Intent, schema: Dict[str, str]) -> List[str]:
    problems: List[str] = []
    for col in intent.columns.values():
        if col.name not in schema:
            problems.append(f"column {col.name} is missing from the output")
            continue
        if not col.type:
            continue
        try:
            want = simple_type(spark, col.type)
        except Exception:  # noqa: BLE001
            problems.append(f"column {col.name}: '{col.type}' is not a Spark type")
            continue
        if schema[col.name] != want:
            problems.append(
                f"column {col.name} is {schema[col.name]}, the intent says {want}: "
                f'cast it with .cast("{want}") ({_pyspark_type(want)})'
            )
    extra = sorted(set(schema) - set(intent.columns))
    if extra:
        problems.append(f"the output has column(s) the intent does not declare: {', '.join(extra)}")
    return problems


def verify_project(
    root: Path,
    name: str,
    *,
    env: str = "dev",
    sample_rows: int = DEFAULT_SAMPLE_ROWS,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> VerifyResult:
    """Prove intent *name* against the code on disk under *root*, in this process."""
    root = Path(root).resolve()
    result = VerifyResult(intent=name)
    intent, problems, _text = load_intent(root, name)
    if intent is None:
        result.static_errors = problems
        return result.decide()
    t0 = time.monotonic()
    errors, ctx, node = _static(root, intent, env)
    result.seconds["static"] = round(time.monotonic() - t0, 2)
    if errors or ctx is None or node is None:
        result.static_errors = errors or ["the pipeline could not be loaded"]
        return result.decide()
    try:
        fn = (
            _load_transform(root, ctx, intent)
            if intent.is_stream
            else _load_function(root, ctx, node)
        )
    except Exception as e:  # noqa: BLE001
        result.static_errors = [f"{intent.node}() cannot be imported: {e}"]
        return result.decide()
    if intent.is_stream:
        return _verify_stream(result, ctx, fn, intent, sample_rows)

    spark = ctx.spark
    t0 = time.monotonic()
    window = sample_window(intent, start_date, end_date)
    real, reason = _observe_inputs(ctx, intent, node, sample_rows, window)
    observed: Dict[str, Dict[str, str]] = {}
    if real is not None:
        for ds, frame in zip(intent.inputs.values(), real, strict=False):
            observed[ds] = {f.name: f.dataType.simpleString() for f in frame.schema.fields}
    result.observed_schemas = observed

    _run_examples(result, spark, fn, intent, node, observed)
    result.seconds["examples"] = round(time.monotonic() - t0, 2)

    t0 = time.monotonic()
    if intent.requires_dates:
        if window.complete:
            result.sample_window = {
                "start_date": str(window.start_date),
                "end_date": str(window.end_date),
            }
        elif real is not None:
            # Computing without a window would call the function with no dates.
            real, reason = (
                None,
                (
                    "the intent requires dates and no window was given: pass --start-date "
                    "and --end-date, or give the examples start_date and end_date"
                ),
            )
    _run_sample(result, spark, fn, intent, node, real, reason, window)
    result.seconds["rules"] = round(time.monotonic() - t0, 2)
    _coverage(result, intent)
    return result.decide()


def _run_examples(
    result: VerifyResult,
    spark: Any,
    fn: Any,
    intent: Intent,
    node: Dict[str, Any],
    observed: Dict[str, Dict[str, str]],
) -> None:
    schemas = example_schemas(intent, observed)
    tolerances = {c.name: c.tolerance for c in intent.columns.values()}
    typed = False
    for ex in intent.examples:
        try:
            frames = [
                build_frame(spark, schemas[ds], ex.given.get(ds, []))
                for ds in intent.inputs.values()
            ]
            out = _call(fn, intent, node, frames, ex)
            rows, schema = _rows_of(out)
        except Exception as e:  # noqa: BLE001 — the code failing on an example is a result
            result.examples.append(
                ExampleResult(ex.name, False, problem=f"{type(e).__name__}: {str(e)[:500]}")
            )
            continue
        if not typed:
            result.type_problems = _type_problems(spark, intent, schema)
            typed = True
        missing, unexpected = match_rows(ex.expect, rows, tolerances)
        ok = not missing and not unexpected
        problem = ""
        if not ok:
            problem = f"expected {len(ex.expect)} row(s), got {len(rows)}"
            if missing:
                problem += f"; {len(missing)} expected row(s) not produced"
            if unexpected:
                problem += f"; {len(unexpected)} row(s) not expected"
        result.examples.append(
            ExampleResult(
                ex.name,
                ok,
                problem=problem,
                missing=_shown(missing),
                unexpected=_shown(unexpected),
                rows_out=len(rows),
            )
        )


def _run_sample(
    result: VerifyResult,
    spark: Any,
    fn: Any,
    intent: Intent,
    node: Dict[str, Any],
    real: Optional[List[Any]],
    reason: str,
    window: Optional[Window] = None,
    *,
    compute: Optional[Any] = None,
) -> None:
    from ducta.ai.intent.render import RUNTIME_ONLY, all_checks
    from ducta.check.core import DFAdapter
    from ducta.check.engine import _execute_check

    result.runtime_only = [
        name
        for name, cfg in all_checks(intent).items()
        if (cfg.get("type") or name) in RUNTIME_ONLY
    ]
    if real is None:
        result.sample_status, result.sample_reason = "skipped", reason
        return
    try:
        result.sample_rows_in = {
            ds: int(frame.count()) for ds, frame in zip(intent.inputs.values(), real, strict=False)
        }
        if compute is not None:
            out = compute(real)
        else:
            out = _call(fn, intent, node, real, window if intent.requires_dates else None)
        out = out.cache() if hasattr(out, "cache") else out
        adapter = DFAdapter(out)
        result.sample_rows_out = int(adapter.count())
    except Exception as e:  # noqa: BLE001
        result.sample_status = "failed"
        result.sample_reason = (
            f"the function failed on the sample: {type(e).__name__}: {str(e)[:300]}"
        )
        return
    for name, cfg in compile_time_checks(intent).items():
        check = _execute_check(name, dict(cfg), out, adapter)
        severity = str(getattr(check.severity, "value", check.severity)).lower()
        result.rules.append(
            RuleResult(name, bool(check.passed), severity, str(check.message)[:300])
        )
    result.sample_status = "checked"


def _coverage(result: VerifyResult, intent: Intent) -> None:
    covered = {
        col
        for ex in intent.examples
        for row in ex.expect
        for col, v in row.items()
        if v is not None
    }
    result.columns_covered = [c for c in intent.columns if c in covered]
    result.columns_uncovered = [c for c in intent.columns if c not in covered]


# ── streaming intents ───────────────────────────────────────────────────────

#: The most one example's micro-batch may take (an ``availableNow`` query stops by itself).
MICRO_BATCH_SECONDS = 300


def _verify_stream(
    result: VerifyResult, ctx: Any, fn: Any, intent: Intent, sample_rows: int
) -> VerifyResult:
    """Examples through a real micro-batch; rules on a static sample of the real inputs.

    Each example's stream rows are written to a scratch folder and read back with
    ``readStream``, run through the transform, and written to a memory sink with
    the intent's output mode and an ``availableNow`` trigger: what a streaming
    query refuses (an aggregation without a watermark in append mode) fails the
    example as it would fail the pipeline, and only what a micro-batch emits is
    compared. Lookups are written as parquet and given to the transform as the
    engine gives them (``params[<name>]``, read with ``ducta.stream.read_lookup``).
    """
    spark = ctx.spark
    t0 = time.monotonic()
    node = {"input": dict(intent.inputs)}
    real, reason = _observe_inputs(ctx, intent, node, sample_rows, Window())
    observed: Dict[str, Dict[str, str]] = {}
    if real is not None:
        for ds, frame in zip(intent.inputs.values(), real, strict=False):
            observed[ds] = {f.name: f.dataType.simpleString() for f in frame.schema.fields}
    result.observed_schemas = observed
    schemas = example_schemas(intent, observed)
    tolerances = {c.name: c.tolerance for c in intent.columns.values()}
    typed = False
    with tempfile.TemporaryDirectory(prefix="ducta-intent-stream-") as tmp:
        for i, ex in enumerate(intent.examples):
            folder = Path(tmp) / f"example_{i}"
            frames = {
                ds: build_frame(spark, schemas[ds], ex.given.get(ds, []))
                for ds in intent.inputs.values()
            }
            try:
                rows, schema = _micro_batch(spark, fn, intent, frames, folder, i)
            except Exception as e:  # noqa: BLE001 — the query failing is the result
                result.examples.append(ExampleResult(ex.name, False, problem=_stream_error(e)))
                continue
            if not typed:
                result.type_problems = _type_problems(spark, intent, schema)
                typed = True
            missing, unexpected = match_rows(ex.expect, rows, tolerances)
            ok = not missing and not unexpected
            problem = ""
            if not ok:
                problem = f"the micro-batch emitted {len(rows)} row(s), expected {len(ex.expect)}"
            result.examples.append(
                ExampleResult(
                    ex.name,
                    ok,
                    problem=problem,
                    missing=_shown(missing),
                    unexpected=_shown(unexpected),
                    rows_out=len(rows),
                )
            )
        result.seconds["examples"] = round(time.monotonic() - t0, 2)

        t0 = time.monotonic()

        def compute(frames: List[Any]) -> Any:
            # The real sample is static: watermarks are ignored, aggregations close.
            by_ds = dict(zip(intent.inputs.values(), frames, strict=False))
            params = _lookup_params(intent, by_ds, Path(tmp) / "sample")
            return fn(by_ds[intent.source[1]], params)

        _run_sample(result, spark, fn, intent, node, real, reason, compute=compute)
    result.seconds["rules"] = round(time.monotonic() - t0, 2)
    _coverage(result, intent)
    return result.decide()


def _lookup_params(intent: Intent, frames: Dict[str, Any], folder: Path) -> Dict[str, Any]:
    """The transform's params: each lookup written as parquet, named as the engine names it."""
    params: Dict[str, Any] = {}
    for param, ds in intent.lookups.items():
        path = folder / f"lookup_{param}"
        frames[ds].write.mode("overwrite").parquet(str(path))
        params[param] = {"dataset": ds, "format": "parquet", "path": str(path), "options": {}}
    return params


def _micro_batch(
    spark: Any, fn: Any, intent: Intent, frames: Dict[str, Any], folder: Path, n: int
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """What one ``availableNow`` micro-batch of the example's stream rows emits."""
    source = frames[intent.source[1]]
    stream_dir = folder / "stream"
    source.write.mode("overwrite").parquet(str(stream_dir))
    stream = spark.readStream.schema(source.schema).parquet(str(stream_dir))
    out = fn(stream, _lookup_params(intent, frames, folder))
    if not getattr(out, "isStreaming", False):
        raise TypeError(
            "the transform must return the streaming DataFrame it was given, transformed"
        )
    schema = {f.name: f.dataType.simpleString() for f in out.schema.fields}
    name = f"ducta_intent_{intent.name}_{n}_{os.getpid()}"
    query = (
        out.writeStream.format("memory")
        .queryName(name)
        .outputMode(intent.output_mode)
        .option("checkpointLocation", str(folder / "checkpoint"))
        .trigger(availableNow=True)
        .start()
    )
    try:
        finished = query.awaitTermination(MICRO_BATCH_SECONDS)
    finally:
        if query.isActive:
            query.stop()
    if finished is False:
        # What the sink holds now is part of a batch: comparing it would mislead.
        spark.catalog.dropTempView(name)
        raise TimeoutError(f"the micro-batch did not finish in {MICRO_BATCH_SECONDS} s")
    try:
        rows = [r.asDict(recursive=True) for r in spark.table(name).collect()]
    finally:
        spark.catalog.dropTempView(name)
    return rows, schema


def _stream_error(e: Exception) -> str:
    """A query's error, first line only (Spark appends the whole plan)."""
    text = str(getattr(e, "desc", None) or e).strip().splitlines()
    first = text[0] if text else ""
    return f"{type(e).__name__}: {first[:400]}"


# ── in a child process ──────────────────────────────────────────────────────


def _child_env() -> Dict[str, str]:
    """This process's environment, with the Ducta it runs first on the child's path."""
    import ducta

    env = dict(os.environ)
    # Linked folders are the real project's: importing from them must not leave
    # __pycache__ behind there.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    source = Path(ducta.__file__).resolve().parent.parent
    if "site-packages" not in source.parts:
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (str(source), env.get("PYTHONPATH", "")) if p
        )
    return env


#: Never copied nor linked: version control, Ducta's own state, environments, caches.
_LEAVE_OUT = {
    ".git",
    state.DIR_NAME,
    ".venv",
    "venv",
    "site-packages",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
}
#: Always copied: the configuration Ducta reads.
_CONFIG_FOLDERS = {"pipelines", "catalog", "quality", "intents", "config"}


def scratch_copy(root: Path, dest: Path, files: Optional[Dict[str, str]] = None) -> None:
    """*root* as the verifier needs it in *dest*, with *files* written in.

    Files at the top and the configuration folders are copied, and so is every
    folder a file of *files* goes in (the draft writes there). Every other
    folder (data, ``lib/`` helpers, models…) is linked: the verifier only
    reads them, so they cost nothing however large they are, and code the draft
    imports from them is found.
    """
    root = Path(root).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    written = {Path(rel).parts[0] for rel in (files or {})}
    for entry in root.iterdir():
        if entry.name in _LEAVE_OUT:
            continue
        target = dest / entry.name
        if entry.is_dir() and not entry.is_symlink():
            if entry.name in _CONFIG_FOLDERS or entry.name in written:
                shutil.copytree(
                    entry, target, ignore=shutil.ignore_patterns(*_LEAVE_OUT), symlinks=True
                )
            else:
                os.symlink(entry, target, target_is_directory=True)
        elif entry.is_symlink():
            os.symlink(os.readlink(entry), target)
        elif entry.is_file():
            shutil.copy2(entry, target)
    for rel, text in (files or {}).items():
        out = (dest / rel).resolve()
        if dest.resolve() not in out.parents:
            raise ValueError(f"'{rel}' is outside the project")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")


def parse_child_output(output: str) -> Optional[VerifyResult]:
    for line in reversed(output.splitlines()):
        if line.startswith(RESULT_MARK):
            try:
                return VerifyResult.from_dict(json.loads(line[len(RESULT_MARK) :]))
            except (ValueError, TypeError):
                return None
    return None


def run_verify(
    root: Path,
    name: str,
    *,
    files: Optional[Dict[str, str]] = None,
    env: str = "dev",
    sample_rows: int = DEFAULT_SAMPLE_ROWS,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    timeout: float = 600,
) -> VerifyResult:
    """:func:`verify_project` in a child process, over a scratch copy with *files* in it."""
    root = Path(root).resolve()
    with tempfile.TemporaryDirectory(prefix="ducta-intent-") as tmp:
        scratch = Path(tmp) / "project"
        scratch_copy(root, scratch, files)
        from ducta.ai.agents.runs import ducta_command

        args = ["-q", "compile", "--verify", name, "--env", env, "--no-lock"]
        args += ["--sample-rows", str(sample_rows), "--output-format", "json"]
        if start_date:
            args += ["--start-date", start_date]
        if end_date:
            args += ["--end-date", end_date]
        command = ducta_command(*args)
        try:
            proc = subprocess.run(
                command,
                cwd=str(scratch),
                capture_output=True,
                text=True,
                timeout=timeout,
                env=_child_env(),
            )
        except subprocess.TimeoutExpired:
            result = VerifyResult(intent=name)
            result.static_errors = [f"verification took longer than {int(timeout)}s"]
            return result.decide()
        parsed = parse_child_output(proc.stdout)
        if parsed is not None:
            return parsed
        result = VerifyResult(intent=name)
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-5:]
        result.static_errors = [
            f"verification did not finish (exit {proc.returncode}): " + " | ".join(tail)
        ]
        return result.decide()
