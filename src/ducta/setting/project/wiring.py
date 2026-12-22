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


def dependency_notes(project: Any) -> List[Problem]:
    """What ``after`` and ``depends_on`` say that the data already says, or does not
    back; a pipeline reading what a stream writes; a stream reading a path another
    stream writes, which no edge comes of (see :mod:`ducta.setting.project.graph`)."""
    from ducta.setting.project.graph import build_graph, same_path_reads

    out: List[Problem] = []
    for pname, graph in build_graph(project.pipelines).items():
        for edge in graph.depends_on:
            if edge.source not in project.pipelines:
                continue  # an error of its own (validation)
            at = _at(project, ("pipelines", pname, "depends_on"), f"pipelines/{pname}")
            shown = ", ".join(edge.datasets)
            if edge.declared and edge.inferred:
                out.append(
                    _note(
                        at,
                        "info",
                        "graph.redundant_depends_on",
                        f"pipeline '{pname}': depends_on '{edge.source}'\n"
                        f"  ← it reads {shown}, which '{edge.source}' writes: the dependency "
                        "is deduced, you can remove it",
                        pipeline=pname,
                    )
                )
            elif edge.declared:
                why = (
                    f"it reads only what a stream of '{edge.source}' writes ({shown}), and "
                    "a stream never completes"
                    if edge.datasets
                    else f"it reads no dataset '{edge.source}' writes"
                )
                out.append(
                    _note(
                        at,
                        "warning",
                        "graph.unbacked_depends_on",
                        f"pipeline '{pname}': depends_on '{edge.source}'\n  ← {why}\n"
                        "  ← keep it if the order is meant; otherwise remove it",
                        pipeline=pname,
                    )
                )
            elif edge.live:
                out.append(
                    _note(
                        _at(project, ("pipelines", pname), f"pipelines/{pname}"),
                        "info",
                        "graph.reads_live_data",
                        f"pipeline '{pname}' reads {shown}\n"
                        f"  ← a stream of '{edge.source}' writes it: running '{pname}' does "
                        "not run it first (a stream never completes), it reads what has landed",
                        pipeline=pname,
                    )
                )
        for nname, edges in graph.nodes.items():
            for edge in edges:
                if edge.declared and edge.inferred:
                    at = _at(
                        project, ("pipelines", pname, "nodes", nname, "after"), f"pipelines/{pname}"
                    )
                    out.append(
                        _note(
                            at,
                            "info",
                            "graph.redundant_after",
                            f"node '{nname}': after '{edge.source}'\n"
                            f"  ← it reads {', '.join(edge.datasets)}, which '{edge.source}' "
                            "writes: the order is deduced, you can remove it",
                            pipeline=pname,
                            node=nname,
                        )
                    )
    linked = {
        (pname, edge.target, edge.source)
        for pname, graph in build_graph(project.pipelines).items()
        for edges in graph.nodes.values()
        for edge in edges
    }
    for pname, reader, writer, path in same_path_reads(project.pipelines):
        if (pname, reader, writer) in linked:
            continue
        at = _at(project, ("pipelines", pname, "nodes", reader), f"pipelines/{pname}")
        out.append(
            _note(
                at,
                "warning",
                "graph.same_path",
                f"node '{reader}' reads {path}\n"
                f"  ← node '{writer}' writes there, but nothing connects them\n"
                "  ← name the dataset in the catalog (write and read it by that name) and "
                f"the order is deduced; or add after: [{writer}]",
                pipeline=pname,
                node=reader,
            )
        )
    return out


def _note(at: str, severity: Any, code: str, message: str, **where: Any) -> Problem:
    return _located(
        at, Problem(severity=severity, code=code, message=message, source="graph", **where)
    )


def _closest(name: str, options: Dict[str, str]) -> Optional[str]:
    close = difflib.get_close_matches(name, list(options), n=1, cutoff=0.6)
    return close[0] if close else None


def _shown_path(name: str) -> str:
    path = _conventional_path(name) or "?"
    return path.replace("${output_path}", "<paths.output>").replace("${environment}", "<env>")
