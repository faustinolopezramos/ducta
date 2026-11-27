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

How the nodes of a validated project connect: advice about connections that load but
probably do not do what was meant. Errors stay in ``validation``; these are warnings.

Each message names one end of the connection on its first line and what is, or is not,
at the other end on the lines starting with ``←``. The location is in ``file``/``line``
(the CLI prints it before the message; the Problems panel shows it beside it).
"""

from __future__ import annotations

import difflib
from typing import Any, Dict, List, Optional, Tuple

from ducta.setting.problems import Problem
from ducta.setting.project.reader import _conventional_path
from ducta.setting.project.schema import StreamNode, deduced_pipeline_type
from ducta.setting.project.validation import node_reads, node_writes

#: Catalog keys that make a dataset a source of its own (read from where it says).
_SOURCE_KEYS = ("query", "catalog_name")


def wiring_problems(project: Any) -> List[Problem]:
    """Datasets read that nothing writes, and a ``type: hybrid`` with no stream."""
    return _unproduced_inputs(project) + _hybrid_without_streams(project)


def _located(where: str, problem: Problem) -> Problem:
    file, sep, line = where.rpartition(":")
    if sep and line.isdigit():
        problem.file, problem.line = file, int(line)
    else:
        problem.file = where
    return problem


def _at(project: Any, key: Tuple[str, ...], fallback: str) -> str:
    return str((getattr(project, "where", None) or {}).get(key) or fallback)


def _is_source(entry: Any) -> bool:
    extras = entry.model_extra or {}
    return bool(entry.path or entry.table or any(extras.get(k) for k in _SOURCE_KEYS))


def _unproduced_inputs(project: Any) -> List[Problem]:
    writers: Dict[str, str] = {}
    for pipeline in project.pipelines.values():
        for nname, node in pipeline.nodes.items():
            for ds in node_writes(node):
                writers.setdefault(ds, nname)
    out: List[Problem] = []
    for pname, pipeline in project.pipelines.items():
        for nname, node in pipeline.nodes.items():
            for ds in node_reads(node):
                entry = project.catalog.get(ds)
                if entry is None or ds in writers or _is_source(entry):
                    continue
                at = _at(project, ("pipelines", pname, "nodes", nname), f"pipelines/{pname}")
                lines = [
                    f"node '{nname}' reads '{ds}'",
                    "  ← no node of the project writes it, and the catalog gives it no "
                    f"path of its own (it would be read from {_shown_path(ds)})",
                ]
                close = _closest(ds, writers)
                if close:
                    lines.append(
                        f"  ← did you mean '{close}', which node '{writers[close]}' writes?"
                    )
                else:
                    lines.append(
                        "  ← if something outside Ducta writes it, give it a path in the catalog"
                    )
                out.append(
                    _located(
                        at,
                        Problem(
                            severity="warning",
                            code="wiring.unproduced_input",
                            message="\n".join(lines),
                            source="wiring",
                            pipeline=pname,
                            node=nname,
                            dataset=ds,
                        ),
                    )
                )
    return out


def _hybrid_without_streams(project: Any) -> List[Problem]:
    out: List[Problem] = []
    for pname, pipeline in project.pipelines.items():
        if "type" not in pipeline.model_fields_set or pipeline.type != "hybrid":
            continue
        if not pipeline.nodes or any(isinstance(n, StreamNode) for n in pipeline.nodes.values()):
            continue
        deduced = deduced_pipeline_type(pipeline.nodes.values())
        at = _at(project, ("pipelines", pname, "type"), f"pipelines/{pname}")
        out.append(
            _located(
                at,
                Problem(
                    severity="warning",
                    code="wiring.hybrid_without_stream",
                    message=f"pipeline '{pname}' is type hybrid\n"
                    "  ← but none of its nodes is a stream, so nothing runs after its batch "
                    f"nodes\n  ← remove 'type' (it is deduced: {deduced})",
                    source="wiring",
                    pipeline=pname,
                ),
            )
        )
    return out


def _closest(name: str, options: Dict[str, str]) -> Optional[str]:
    close = difflib.get_close_matches(name, list(options), n=1, cutoff=0.6)
    return close[0] if close else None


def _shown_path(name: str) -> str:
    path = _conventional_path(name) or "?"
    return path.replace("${output_path}", "<paths.output>").replace("${environment}", "<env>")
