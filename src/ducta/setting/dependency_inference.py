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
"""

from typing import Any, Dict, List, Optional, Tuple

from loguru import logger  # type: ignore

_DEPENDENCY_KEYS = ("dependencies", "depends_on")


def normalize_dependencies(dependencies: Any) -> List[Any]:
    """Normalize dependencies to a consistent list format."""
    if dependencies is None:
        return []
    elif isinstance(dependencies, str):
        return [dependencies]
    elif isinstance(dependencies, dict):
        return list(dependencies.keys())
    elif isinstance(dependencies, list):
        return dependencies
    else:
        return [str(dependencies)]


def extract_dependency_name(dependency: Any) -> str:
    """Extract dependency name from various formats."""
    if isinstance(dependency, str):
        return dependency
    elif isinstance(dependency, dict):
        if len(dependency) != 1:
            raise ValueError(f"Dict dependency must have exactly one key-value pair: {dependency}")
        return str(next(iter(dependency.keys())))
    elif dependency is None:
        raise ValueError("Dependency cannot be None")
    else:
        raise TypeError(f"Unsupported dependency type: {type(dependency)} - {dependency}")


def extract_pipeline_nodes(pipeline: Dict[str, Any]) -> List[str]:
    """Extract node names from pipeline configuration."""
    pipeline_nodes_raw = pipeline.get("nodes", [])
    pipeline_nodes = []
    for node in pipeline_nodes_raw:
        if isinstance(node, str):
            pipeline_nodes.append(node)
        elif isinstance(node, dict):
            if len(node) == 1:
                pipeline_nodes.append(next(iter(node)))
            elif "name" in node:
                pipeline_nodes.append(node["name"])
            else:
                raise ValueError(f"Invalid node format in pipeline: {node}")
        else:
            pipeline_nodes.append(str(node))
    return pipeline_nodes


def get_node_dependencies(node_config: Dict[str, Any]) -> List[str]:
    """Extract and normalize a node's declared dependencies."""
    normalized_deps: List[str] = []
    seen = set()
    for key in _DEPENDENCY_KEYS:
        for dep in normalize_dependencies(node_config.get(key, [])):
            try:
                dep_name = extract_dependency_name(dep)
            except (TypeError, ValueError) as e:
                logger.error(f"Error processing dependency {dep}: {str(e)}")
                raise
            if dep_name not in seen:
                seen.add(dep_name)
                normalized_deps.append(dep_name)
    return normalized_deps


#: Keys an inline connector config (a streaming source, say) uses. A
#: ``{param_name: dataset_key}`` map may reuse these names for its parameters
#: (``inputs: {schema: silver.schema_df}``), so the keys alone prove nothing:
#: ``_is_inline_connector_config`` also looks at the values.
_INLINE_CONFIG_MARKERS = frozenset({"format", "options", "schema", "path"})


def _is_inline_connector_config(keys: Dict[Any, Any]) -> bool:
    """Tell an inline connector config from a ``{param: dataset_key}`` map.

    ``NodeSchema.input`` accepts ``Dict[str, Any]`` for both. A config needs a
    marker key *and* a value no dataset key could be: a non-string (``options``
    is a mapping), a path or URI (dataset keys are dotted names, never contain
    ``/``), or the canonical ``format`` + another marker pair.
    """
    markers = _INLINE_CONFIG_MARKERS & {str(k).lower() for k in keys}
    if not markers:
        return False
    values = list(keys.values())
    if any(not isinstance(v, str) for v in values):
        return True
    if any("/" in v for v in values):
        return True
    return "format" in markers and len(markers) > 1


def is_streaming_node(node_config: Dict[str, Any]) -> bool:
    """Whether a compiled node is a stream (``kind: stream``)."""
    return str((node_config or {}).get("type") or "").lower() == "streaming"


def _named_dataset(spec: Any) -> Optional[str]:
    """The catalog dataset an inline source or sink stands for.

    The loader compiles a stream's ``input: silver.x`` (and ``output``) to the
    connector config the engine reads, keeping the name under ``dataset``."""
    if isinstance(spec, dict) and "format" in spec:
        named = spec.get("dataset")
        if isinstance(named, str) and named.strip():
            return named.strip()
    return None


def stream_lookups(node_config: Dict[str, Any]) -> List[str]:
    """The datasets a stream joins with (``stream.lookups``), which the loader puts in
    its transform's params with their names."""
    if not is_streaming_node(node_config):
        return []
    function = (node_config or {}).get("function")
    params = function.get("params") if isinstance(function, dict) else None
    if not isinstance(params, dict):
        return []
    return [name for name in (_named_dataset(v) for v in params.values()) if name]


def extract_input_keys(node_config: Dict[str, Any], *, node: str = "?") -> List[str]:
    """Return the dataset keys a node consumes: its inputs, or a stream's named
    input and lookups."""
    keys = (node_config or {}).get("input")
    named = _named_dataset(keys)
    if named is not None:
        found = [named]
    else:
        found = _normalize_dataset_keys(keys, node=node, field="input")
    return list(dict.fromkeys([*found, *stream_lookups(node_config)]))


def extract_output_keys(node_config: Dict[str, Any], *, node: str = "?") -> List[str]:
    """Return the dataset keys a node produces (``output``, or a stream's named
    sink), pure and non-raising."""
    keys = (node_config or {}).get("output")
    named = _named_dataset(keys)
    if named is not None:
        return [named]
    return _normalize_dataset_keys(keys, node=node, field="output")


def _normalize_dataset_keys(keys: Any, *, node: str = "?", field: str = "input") -> List[str]:
    """Coerce an input/output declaration to a clean list of dataset-key strings."""
    if keys is None:
        return []
    if isinstance(keys, str):
        return [keys.strip()] if keys.strip() else []
    if isinstance(keys, dict):
        if not keys:
            return []
        if _is_inline_connector_config(keys):
            logger.debug(
                "Node '{}': '{}' is an inline connector config, not dataset "
                "references; no dependency edges inferred from it.",
                node,
                field,
            )
            return []
        if all(isinstance(v, str) and v.strip() for v in keys.values()):
            return [v.strip() for v in keys.values()]
        bad = sorted(k for k, v in keys.items() if not (isinstance(v, str) and v.strip()))
        logger.warning(
            "Node '{}': '{}' is a {{name: dataset_key}} map but {} do(es) not map to a "
            "non-empty string, so no dependency edges can be inferred from it and the "
            "node may be scheduled before whatever produces its data. Fix the "
            "declaration, or move the extra settings out of '{}'.",
            node,
            field,
            bad,
            field,
        )
        return []
    if isinstance(keys, (list, tuple)):
        usable = [k.strip() for k in keys if isinstance(k, str) and k.strip()]
        if len(usable) != len(list(keys)):
            logger.warning(
                "Node '{}': {} entr(y/ies) in '{}' are not non-empty strings and were "
                "ignored for dependency inference.",
                node,
                len(list(keys)) - len(usable),
                field,
            )
        return usable
    logger.warning(
        "Node '{}': '{}' is a {}, which is not a valid dataset declaration "
        "(expected a string, a list, or a {{name: dataset_key}} map); no dependency "
        "edges inferred.",
        node,
        field,
        type(keys).__name__,
    )
    return []


def _dedupe_merge(explicit: List[str], inferred: List[str]) -> List[str]:
    """Explicit entries first, then any inferred entry not already present.

    Shared by ``resolve_node_dependencies`` and ``merge_pipeline_depends_on``,
    which previously each carried an identical copy of this merge loop.
    """
    merged = list(explicit)
    for dep in inferred:
        if dep not in merged:
            merged.append(dep)
    return merged


def build_producer_map(
    pipeline_nodes: List[str], node_configs: Dict[str, Dict[str, Any]]
) -> Dict[str, List[str]]:
    """Map each produced dataset key → the node(s) in *pipeline_nodes* producing it."""
    producers: Dict[str, List[str]] = {}
    for node in pipeline_nodes:
        for out_key in extract_output_keys(node_configs.get(node, {}) or {}, node=node):
            bucket = producers.setdefault(out_key, [])
            if node not in bucket:
                bucket.append(node)
    return producers


def resolve_node_dependencies(
    pipeline_nodes: List[str],
    node_configs: Dict[str, Dict[str, Any]],
    *,
    warn: bool = True,
) -> Dict[str, List[str]]:
    """Return the merged (explicit ∪ inferred) dependency list for every node."""
    producers = build_producer_map(pipeline_nodes, node_configs)

    resolved: Dict[str, List[str]] = {}
    for node in pipeline_nodes:
        cfg = node_configs.get(node, {}) or {}
        explicit = get_node_dependencies(cfg)

        inferred: List[str] = []
        for in_key in extract_input_keys(cfg, node=node):
            for producer in producers.get(in_key, []):
                if producer != node and producer not in inferred:
                    inferred.append(producer)

        resolved[node] = _dedupe_merge(explicit, inferred)

        if warn:
            _warn_on_mismatch(node, explicit, inferred)

    return resolved


def _warn_on_mismatch(node: str, explicit: List[str], inferred: List[str]) -> None:
    """Surface disagreements between hand-written and data-derived dependencies."""
    auto_added = [d for d in inferred if d not in explicit]
    if auto_added:
        log = logger.info if explicit else logger.debug
        log(
            "Node '{}': inferred dependency on {} from shared dataset(s); "
            "you can omit it from `dependencies`.",
            node,
            auto_added,
        )

    unbacked = [d for d in explicit if d not in inferred]
    if unbacked:
        logger.debug(
            "Node '{}': declared dependency on {} is not backed by a shared dataset "
            "(ordering-only, or a stale declaration).",
            node,
            unbacked,
        )


def infer_pipeline_edges(
    pipelines_config: Dict[str, Any],
    nodes_config: Dict[str, Dict[str, Any]],
) -> Dict[str, List[Tuple[str, str, bool]]]:
    """Every dataset that crosses from one pipeline to another, per reading pipeline:
    ``(producer pipeline, dataset, live)``.

    ``live`` is true when a stream writes the dataset: a stream never completes, so
    a pipeline reading what it writes does not wait for it (it is no chain step)."""
    # dataset key → {pipeline producing it: whether a stream writes it there}
    producers: Dict[str, Dict[str, bool]] = {}
    produced_in: Dict[str, set] = {}
    consumed_in: Dict[str, List[str]] = {}
    for pname, pcfg in pipelines_config.items():
        nodes = extract_pipeline_nodes(pcfg if isinstance(pcfg, dict) else {"nodes": []})
        produced: set = set()
        consumed: List[str] = []
        for node in nodes:
            cfg = nodes_config.get(node, {}) or {}
            for key in extract_output_keys(cfg, node=node):
                produced.add(key)
                live = producers.setdefault(key, {}).get(pname, True)
                producers[key][pname] = live and is_streaming_node(cfg)
            consumed += [k for k in extract_input_keys(cfg, node=node) if k not in consumed]
        produced_in[pname] = produced
        consumed_in[pname] = consumed

    edges: Dict[str, List[Tuple[str, str, bool]]] = {}
    for pname in pipelines_config:
        found: List[Tuple[str, str, bool]] = []
        for key in consumed_in[pname]:
            if key in produced_in[pname]:
                continue
            for producer, live in sorted(producers.get(key, {}).items()):
                if producer != pname:
                    found.append((producer, key, live))
        edges[pname] = found
    return edges


def dataset_writers(
    pipelines_config: Dict[str, Any],
    nodes_config: Dict[str, Dict[str, Any]],
) -> Dict[str, List[Tuple[str, str]]]:
    """Each dataset key → the ``(pipeline, node)`` pairs that write it."""
    writers: Dict[str, List[Tuple[str, str]]] = {}
    for pname, pcfg in pipelines_config.items():
        for node in extract_pipeline_nodes(pcfg if isinstance(pcfg, dict) else {"nodes": []}):
            for key in extract_output_keys(nodes_config.get(node, {}) or {}, node=node):
                pair = (pname, node)
                if pair not in writers.setdefault(key, []):
                    writers[key].append(pair)
    return writers


def infer_pipeline_depends_on(
    pipelines_config: Dict[str, Any],
    nodes_config: Dict[str, Dict[str, Any]],
) -> Dict[str, List[str]]:
    """Infer inter-pipeline ``depends_on`` from cross-pipeline dataset flow (not from
    what a stream writes: see :func:`infer_pipeline_edges`)."""
    inferred: Dict[str, List[str]] = {}
    for pname, edges in infer_pipeline_edges(pipelines_config, nodes_config).items():
        inferred[pname] = list(dict.fromkeys(p for p, _ds, live in edges if not live))
    return inferred


def merge_pipeline_depends_on(
    pipelines_config: Dict[str, Any],
    nodes_config: Dict[str, Dict[str, Any]],
) -> Dict[str, List[str]]:
    """Return explicit ∪ inferred ``depends_on`` for every pipeline."""
    from ducta.setting.pipeline_dependency_resolver import _get_depends_on

    inferred = infer_pipeline_depends_on(pipelines_config, nodes_config)
    merged: Dict[str, List[str]] = {}
    for pname, pcfg in pipelines_config.items():
        explicit = _get_depends_on(pcfg)
        merged[pname] = _dedupe_merge(explicit, inferred.get(pname, []))
    return merged
