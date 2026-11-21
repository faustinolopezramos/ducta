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

The project files an intent amounts to, written by Ducta without a model.

A model writes only the body of one function. The pipeline YAML (one node, its
inputs, its output and the checks the intent implies) comes from here, so it is
the same every time for the same intent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml  # type: ignore[import-untyped]

from ducta.ai.intent.spec import INTENT_SUFFIX, INTENTS_DIR, Intent

STUB = 'raise NotImplementedError("written by `ducta compile`")'

#: Checks whose verdict depends on the clock or on earlier runs: they run with
#: the pipeline, never while compiling.
RUNTIME_ONLY = frozenset(
    {
        "freshness",
        "anomaly_detection",
        "incremental_volume",
        "drift_detection",
        "schema_drift",
        "statistical",
        "prediction_drift",
    }
)


def derived_checks(intent: Intent) -> Dict[str, Any]:
    """The checks the intent's columns and grain stand for, in Ducta's syntax."""
    checks: Dict[str, Any] = {}
    if intent.columns:
        checks["schema"] = {"expected_columns": list(intent.columns), "strict": True}
    not_null = [c.name for c in intent.columns.values() if c.not_null]
    if not_null:
        checks["null_rate"] = {"columns": not_null, "threshold": 0.0}
    if intent.grain:
        checks["duplicates"] = {"columns": list(intent.grain), "max_duplicate_rate": 0.0}
    for col in intent.columns.values():
        if col.min is None and col.max is None:
            continue
        cfg: Dict[str, Any] = {"type": "range", "column": col.name}
        if col.min is not None:
            cfg["min"] = _plain(col.min)
        if col.max is not None:
            cfg["max"] = _plain(col.max)
        # One range entry per column: a named instance (`type:`) keeps them apart.
        checks[f"range_{col.name}"] = cfg
    return checks


def all_checks(intent: Intent) -> Dict[str, Any]:
    """Derived checks first, then the intent's own rules (a rule wins a name clash)."""
    checks = derived_checks(intent)
    checks.update({k: dict(v) for k, v in intent.rules.items()})
    return checks


def compile_time_checks(intent: Intent) -> Dict[str, Any]:
    """The checks that can be judged on a sample now (not the clock-bound ones)."""
    return {
        name: cfg
        for name, cfg in all_checks(intent).items()
        if (cfg.get("type") or name) not in RUNTIME_ONLY
    }


def _plain(value: float) -> Any:
    return int(value) if float(value).is_integer() else value


def module_rel(folder: str, intent: Intent) -> str:
    return f"{folder}/{intent.name}.py"


def pipeline_rel(intent: Intent) -> str:
    return f"pipelines/{intent.name}.yaml"


def code_folder(root: Path) -> str:
    from ducta.project_store.code_index import code_folder as _folder

    return _folder(Path(root))


def owned_files(root: Path, intent: Intent) -> List[str]:
    """The project files an intent writes, and nothing else."""
    return [pipeline_rel(intent), module_rel(code_folder(root), intent)]


def signature_params(intent: Intent) -> List[str]:
    params = list(intent.inputs)
    if intent.requires_dates:
        params += ["start_date", "end_date"]
    return params


def module_header(intent: Intent) -> str:
    """Comment lines (not a docstring, so a model's own docstring is left alone)."""
    return (
        f"# {intent.name}: compiled from {INTENTS_DIR}/{intent.name}{INTENT_SUFFIX}.\n"
        "# Edit it freely, then prove it again without a model:\n"
        f"#     ducta compile --verify {intent.name}\n"
    )


def with_header(intent: Intent, source: str) -> str:
    """*source* with the module header on top (once)."""
    header = module_header(intent)
    return source if source.startswith(header) else header + "\n" + source.lstrip("\n")


def stub_module(intent: Intent) -> str:
    params = ", ".join(signature_params(intent) + ["**kwargs"])
    return f"{module_header(intent)}\n\ndef {intent.node}({params}):\n    {STUB}\n"


def is_stub(source: str) -> bool:
    return STUB in source


def pipeline_yaml(intent: Intent, folder: str) -> str:
    quality: Dict[str, Any] = {"fail_fast": False, "checks": all_checks(intent)}
    quality["gate"] = {"max_errors": 0}
    node: Dict[str, Any] = {
        "description": _first_line(intent.want),
        "run": f"{folder}.{intent.name}:{intent.node}",
        "inputs": dict(intent.inputs),
        "outputs": [intent.produces],
        "quality": quality,
    }
    doc: Dict[str, Any] = {
        "description": _first_line(intent.want),
        "type": "batch",
        "requires_dates": intent.requires_dates,
        "nodes": {intent.node: node},
    }
    header = (
        f"# Compiled from {INTENTS_DIR}/{intent.name}{INTENT_SUFFIX} by `ducta compile`.\n"
        "# Change the intent and compile again; the checks below come from it.\n"
    )
    body = yaml.safe_dump(
        doc, sort_keys=False, allow_unicode=True, width=100, default_flow_style=None
    )
    return header + body


def _first_line(text: str) -> str:
    """The first sentence of *text*, on one line (a description, not the whole want)."""
    line = " ".join((text or "").split())
    sentence = line.split(". ")[0].rstrip(".")
    return sentence if len(sentence) <= 120 else sentence[:117].rsplit(" ", 1)[0] + "..."


def render(root: Path, intent: Intent, module_source: Optional[str] = None) -> Dict[str, str]:
    """Project-relative path → full text, for the files *intent* compiles into."""
    folder = code_folder(root)
    return {
        pipeline_rel(intent): pipeline_yaml(intent, folder),
        module_rel(folder, intent): module_source
        if module_source is not None
        else stub_module(intent),
    }


def refresh_pipeline(root: Path, intent: Intent) -> Optional[str]:
    """Write the intent's pipeline YAML again when it no longer matches the intent;
    its project-relative path when it did, else ``None``.

    Ducta writes that file (its checks come from the intent's columns, grain and
    rules), never the model or the person. Without this, an intent whose rules
    changed was proved and locked against the new rules while the pipeline kept
    running the old ones. The function's code is left alone.
    """
    from ducta.ai.store import atomic_write_text

    rel = pipeline_rel(intent)
    target = Path(root) / rel
    if not target.is_file():
        return None  # not compiled yet: `ducta compile` (or --stub) writes it
    text = pipeline_yaml(intent, code_folder(root))
    if target.read_text(encoding="utf-8") == text:
        return None
    atomic_write_text(target, text)
    return rel
