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

What waits for what in a project, and why: the edges between the nodes of each
pipeline and between pipelines, each with the datasets that make it and whether
the files declare it (``after``, ``depends_on``), the data implies it, or both.

The data's edges are the ones the engine follows (``dependency_inference`` on the
compiled project finds the same): a node reading a catalog dataset waits for the
node of its pipeline writing it (a transform's ``inputs``, a stream's named
``input`` and its ``lookups``), and a pipeline reading one another pipeline writes
waits for that pipeline, unless a stream writes it (``live``: a stream never
completes, so nothing waits for it).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ducta.setting.project.schema import PipelineFile, StreamNode
from ducta.setting.project.validation import node_reads, node_writes


@dataclass
class Edge:
    """``target`` waits for ``source`` (both nodes, or both pipelines)."""

    source: str
    target: str
    #: The catalog datasets that connect them (empty: only declared).
    datasets: List[str] = field(default_factory=list)
    #: Written in the files (``after`` for nodes, ``depends_on`` for pipelines).
    declared: bool = False
    #: A stream writes every one of ``datasets``: the reader does not wait for it.
    live: bool = False

    @property
    def inferred(self) -> bool:
        """Implied by the data, so the files need not say it."""
        return bool(self.datasets) and not self.live

    @property
    def waits(self) -> bool:
        """Whether running ``target`` runs ``source`` first."""
        return self.declared or self.inferred

    def to_dict(self) -> Dict[str, Any]:
        return {**asdict(self), "inferred": self.inferred}


@dataclass
class PipelineGraph:
    """The edges of one pipeline: the pipelines it reads from, and its nodes'."""

    depends_on: List[Edge] = field(default_factory=list)
    nodes: Dict[str, List[Edge]] = field(default_factory=dict)


def _edge(edges: Dict[str, Edge], source: str, target: str) -> Edge:
    if source not in edges:
        edges[source] = Edge(source, target)
    return edges[source]


def build_graph(
    pipelines: Dict[str, PipelineFile],
) -> Dict[str, PipelineGraph]:
    """Every edge of the project, by the pipeline that waits."""
    writer_of: Dict[str, Tuple[str, str, bool]] = {}
    for pname, pipeline in pipelines.items():
        for nname, node in pipeline.nodes.items():
            for ds in node_writes(node):
                writer_of.setdefault(ds, (pname, nname, isinstance(node, StreamNode)))

    out: Dict[str, PipelineGraph] = {}
    for pname, pipeline in pipelines.items():
        local = {ds: n for n, node in pipeline.nodes.items() for ds in node_writes(node)}
        graph = PipelineGraph()
        upstream: Dict[str, Edge] = {}
        for dep in pipeline.depends_on:
            _edge(upstream, dep, pname).declared = True
        live_only: Dict[str, bool] = {}
        for nname, node in pipeline.nodes.items():
            waits: Dict[str, Edge] = {}
            for dep in node.after:
                _edge(waits, dep, nname).declared = True
            for ds in node_reads(node):
                if ds in local:
                    writer = local[ds]
                    if writer != nname:  # reading what you also write is an upsert
                        edge = _edge(waits, writer, nname)
                        if ds not in edge.datasets:
                            edge.datasets.append(ds)
                    continue
                found = writer_of.get(ds)
                if found is None or found[0] == pname:
                    continue
                other, _writer, stream = found
                edge = _edge(upstream, other, pname)
                if ds not in edge.datasets:
                    edge.datasets.append(ds)
                live_only[other] = live_only.get(other, True) and stream
            graph.nodes[nname] = list(waits.values())
        for other, edge in upstream.items():
            edge.live = bool(edge.datasets) and live_only.get(other, False)
        graph.depends_on = list(upstream.values())
        out[pname] = graph
    return out


def project_graph(project: Any, pipeline: Optional[str] = None) -> Dict[str, Any]:
    """The project's graph as plain data: per pipeline, the pipelines it waits for
    (``depends_on``), its nodes' edges, and what ``ducta start -p`` runs (``chain``)."""
    from ducta.setting.pipeline_dependency_resolver import PipelineDependencyResolver

    graph = build_graph(project.pipelines)
    waits = pipeline_waits(graph)
    names = [pipeline] if pipeline else list(graph)
    return {
        "pipelines": {
            name: {
                "depends_on": [e.to_dict() for e in graph[name].depends_on],
                "nodes": {n: [e.to_dict() for e in es] for n, es in graph[name].nodes.items()},
                "chain": PipelineDependencyResolver.resolve_execution_chain(
                    name, {p: {} for p in graph}, waits
                ),
            }
            for name in names
        }
    }


def pipeline_waits(graph: Dict[str, PipelineGraph]) -> Dict[str, List[str]]:
    """The pipelines each pipeline runs first: declared ones, then the data's."""
    return {
        name: [e.source for e in g.depends_on if e.waits and e.source in graph]
        for name, g in graph.items()
    }


def _normal_path(path: Optional[str]) -> Optional[str]:
    """A path as the engine sees it, for comparing two spellings of one place."""
    if not path:
        return None
    from ducta.setting.project.compiler import _placeholders

    text = re.sub(r"(?<!:)/{2,}", "/", str(_placeholders(path)).strip()).rstrip("/")
    return text or None


def same_path_reads(pipelines: Dict[str, PipelineFile]) -> List[Tuple[str, str, str, str]]:
    """Streams reading, by a path of their own, where another stream writes by a path of
    its own: ``(pipeline, reader, writer, path)``. No edge comes of it; naming the dataset
    in the catalog makes one. (A path that is a catalog dataset's location is the
    preflight's: it names the dataset to write instead.)"""
    writes: Dict[str, str] = {}
    for pipeline in pipelines.values():
        for nname, node in pipeline.nodes.items():
            if isinstance(node, StreamNode) and node.stream.output_dataset is None:
                path = _normal_path(getattr(node.stream.output, "path", None))
                if path:
                    writes.setdefault(path, nname)
    found = []
    for pname, pipeline in pipelines.items():
        for nname, node in pipeline.nodes.items():
            if not isinstance(node, StreamNode) or node.stream.input_dataset is not None:
                continue
            path = _normal_path(getattr(node.stream.input, "path", None))
            writer = writes.get(path or "")
            if path and writer and writer != nname:
                found.append((pname, nname, writer, path))
    return found


__all__ = [
    "Edge",
    "PipelineGraph",
    "build_graph",
    "pipeline_waits",
    "project_graph",
    "same_path_reads",
]
