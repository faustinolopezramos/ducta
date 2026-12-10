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

``ducta stream reset``: start stream nodes from scratch.

A node's checkpoint remembers how far it read and the state it keeps. Changing the
node's logic (another aggregation key, a new stateful step) makes that state
unreadable, and the query fails the same way on every restart; reprocessing a
source from the beginning needs the same thing. Resetting removes, per node:

* its checkpoint (``<base>/<pipeline>/<node>``);
* the ``_spark_metadata`` log of a parquet/json/csv sink. Without it Spark would
  take the new query's batches 0..N for ones already written, and skip them
  without a word; a node that now writes batch by batch (merge, quarantine,
  quality) would write files Spark's readers never list.

Data is never touched: the sink's files, the quarantine and the stream journal
stay. Old files of a native file sink are no longer listed in its log, so Spark
readers of the folder ignore them. Nothing is reset while a run of the pipeline is
alive (its journal says so), and only local paths are deleted: a cloud path is
listed for the user to remove.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from ducta.stream.checkpoints import CheckpointManager, looks_like_checkpoint_tree
from ducta.stream.context_utils import get_context_value
from ducta.stream.exceptions import StreamingConfigurationError
from ducta.stream.journal import FINAL_STATUSES, iter_runs, journal_base

#: Native file sinks whose ``_spark_metadata`` remembers the batches written.
_FILE_SINKS = frozenset({"parquet", "json", "csv"})
SINK_LOG_DIR = "_spark_metadata"


@dataclass
class NodeReset:
    """What resetting one node removes."""

    node: str
    checkpoint: str
    #: A native file sink's batch log, when the node has one.
    sink_log: Optional[str] = None

    def paths(self) -> List[str]:
        return [self.checkpoint] + ([self.sink_log] if self.sink_log else [])


@dataclass
class ResetResult:
    removed: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)  # nothing there: nothing to do
    manual: List[str] = field(default_factory=list)  # on cloud storage
    refused: List[str] = field(default_factory=list)  # not a checkpoint / log

    @property
    def ok(self) -> bool:
        return not self.refused


def _stream_nodes(context: Any, pipeline_name: str) -> List[Dict[str, Any]]:
    from ducta.stream.plan import _resolve_nodes, _split_hybrid

    config = (get_context_value(context, "pipelines_config", {}) or {}).get(pipeline_name)
    if not isinstance(config, dict):
        raise StreamingConfigurationError(f"Pipeline '{pipeline_name}' not found")
    nodes = [n for n in _resolve_nodes(context, config) if not n.get("_missing")]
    if str(config.get("type") or "").lower() == "hybrid":
        nodes, _batch = _split_hybrid(context, nodes)
    return nodes


def _sink_log(node_config: Dict[str, Any]) -> Optional[str]:
    from ducta.stream.query_manager import single_spec

    output = single_spec(node_config, "output")
    if not isinstance(output, dict):
        return None
    if str(output.get("format") or "").lower() not in _FILE_SINKS:
        return None
    path = output.get("path")
    return f"{str(path).rstrip('/')}/{SINK_LOG_DIR}" if path else None


def reset_targets(
    context: Any, pipeline_name: str, nodes: Optional[Iterable[str]] = None
) -> List[NodeReset]:
    """What resetting *nodes* (default: every stream node) of the pipeline removes."""
    from ducta.stream.plan import _checkpoint_for

    configs = _stream_nodes(context, pipeline_name)
    by_name = {str(c.get("name")): c for c in configs}
    wanted = list(nodes) if nodes else list(by_name)
    unknown = [n for n in wanted if n not in by_name]
    if unknown:
        raise StreamingConfigurationError(
            f"Pipeline '{pipeline_name}' has no stream node {', '.join(map(repr, unknown))} "
            f"(stream nodes: {', '.join(sorted(by_name)) or 'none'})"
        )
    targets = []
    for name in wanted:
        cfg = by_name[name]
        checkpoint = _checkpoint_for(context, name, pipeline_name, cfg.get("streaming") or {})
        targets.append(NodeReset(name, checkpoint, _sink_log(cfg)))
    return targets


def live_runs(context: Any, pipeline_name: str) -> List[str]:
    """Run ids of *pipeline_name* whose journal says they are still running."""
    base = journal_base(context)
    if not base:
        return []
    return [
        str(run.get("run_id"))
        for run in iter_runs(base, pipeline_name)
        if run.get("status") not in FINAL_STATUSES and run.get("status") != "interrupted"
    ]


def _local(path: str) -> Path:
    return Path(path[len("file://") :] if path.startswith("file://") else path)


def apply_reset(targets: List[NodeReset]) -> ResetResult:
    """Remove what *targets* name; refuses any folder that is not what it should be."""
    result = ResetResult()
    for target in targets:
        for path in target.paths():
            if CheckpointManager.is_cloud_path(path):
                result.manual.append(path)
                continue
            local = _local(path)
            if not local.exists():
                result.missing.append(path)
                continue
            is_log = path == target.sink_log
            if not local.is_dir() or (not is_log and not looks_like_checkpoint_tree(local)):
                result.refused.append(f"{path} (does not look like a checkpoint)")
                continue
            if is_log and any(
                not name.isdigit() and not name.endswith(".compact")
                for name in os.listdir(local)
                if not name.startswith(".")
            ):
                result.refused.append(f"{path} (does not look like a file sink's batch log)")
                continue
            shutil.rmtree(local)
            result.removed.append(path)
    return result
