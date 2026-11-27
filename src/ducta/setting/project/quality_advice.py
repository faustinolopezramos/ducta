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

Advice about data-quality blocks that load but probably do not check what was meant.
Errors stay in ``validation``; these are warnings.

A check names columns (``column``, ``columns``) that Ducta cannot see without running.
When the dataset's contract declares its columns (``schema.expected_columns``), a name
outside that list is almost always a typo, and the check would fail at run time.
"""

from __future__ import annotations

import difflib
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ducta.setting.problems import Problem
from ducta.setting.project.schema import ChecksBlock, TransformNode


def quality_problems(project: Any) -> List[Problem]:
    """Columns a check names that the dataset's declared columns do not include."""
    declared = {name: cols for name, entry in project.catalog.items() if (cols := _declared(entry))}
    if not declared:
        return []
    profiles = ((project.project.settings.get("quality") or {}).get("profiles")) or {}
    where = getattr(project, "where", {}) or {}
    out: List[Problem] = []

    def check(
        block: Optional[ChecksBlock], dataset: str, base: Tuple[str, ...], **ids: Any
    ) -> None:
        columns = declared.get(dataset)
        if block is None or not columns:
            return
        for cname, entry in _entries(block, profiles).items():
            for column in _named_columns(entry):
                if column in columns:
                    continue
                close = difflib.get_close_matches(column, columns, n=1, cutoff=0.6)
                at = (
                    where.get((*base, "checks", cname))
                    or where.get((*base, cname))
                    or where.get(base)
                    or "?"
                )
                file, _, line = at.rpartition(":")
                lines = [
                    f"check '{cname}' names column '{column}'",
                    f"  ← '{dataset}' declares its columns (schema.expected_columns) and "
                    f"'{column}' is not one of them",
                ]
                if close:
                    lines.append(f"  ← did you mean '{close[0]}'?")
                out.append(
                    Problem(
                        severity="warning",
                        code="quality.unknown_column",
                        message="\n".join(lines),
                        source="quality",
                        file=file if line.isdigit() else at,
                        line=int(line) if line.isdigit() else None,
                        dataset=dataset,
                        **ids,
                    )
                )

    for name, entry in project.catalog.items():
        check(entry.quality, name, ("catalog", name, "quality"))
    for pname, pipeline in project.pipelines.items():
        for nname, node in pipeline.nodes.items():
            base = ("pipelines", pname, "nodes", nname)
            ids = {"pipeline": pname, "node": nname}
            # What a node returns is what every output receives: any output's declared
            # columns describe it.
            output = next((ds for ds in node.outputs if ds in declared), None)
            if output is not None:
                check(node.quality, output, (*base, "quality"), **ids)
            if isinstance(node, TransformNode):
                params = node.inputs if isinstance(node.inputs, dict) else {}
                for target, block in node.input_checks.items():
                    dataset = params.get(target, target)
                    check(block, dataset, (*base, "input_checks", target), **ids)
    return out


def _declared(entry: Any) -> List[str]:
    block = getattr(entry, "quality", None)
    schema = (getattr(block, "checks", None) or {}).get("schema") or {}
    columns = schema.get("expected_columns") if isinstance(schema, dict) else None
    return [str(c) for c in columns] if isinstance(columns, list) else []


def _entries(block: ChecksBlock, profiles: Dict[str, Any]) -> Dict[str, Any]:
    profile = profiles.get(block.profile or "") if isinstance(profiles, dict) else None
    entries: Dict[str, Any] = {}
    if isinstance(profile, dict) and isinstance(profile.get("checks"), dict):
        entries.update(profile["checks"])
    entries.update(block.checks)
    return entries


def _named_columns(entry: Any) -> Iterable[str]:
    if not isinstance(entry, dict) or entry.get("enabled") is False:
        return []
    names: List[str] = []
    if isinstance(entry.get("column"), str):
        names.append(entry["column"])
    if isinstance(entry.get("columns"), list):
        names.extend(str(c) for c in entry["columns"] if isinstance(c, str))
    return names
