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

# Which columns the configured checks will measure, so a frame is read as few times
# as possible: persisted once for its checks and measured in one Spark job.

from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Tuple

from loguru import logger  # type: ignore

from ducta.check.core import DFAdapter


def _entry_columns(config: Dict[str, Any], key: str) -> List[str]:
    value = config.get(key)
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [c for c in value if isinstance(c, str)]
    return []


def metric_needs(entries: List[Any], adapter: DFAdapter) -> Tuple[List[str], List[str], List[str]]:
    """``(null, min/max, mean/std)`` columns the built-in checks in *entries* will measure.

    Read from the configs, so :meth:`DFAdapter.prefetch` can measure all of them in one
    job instead of one job per check (per column, for some). A check not listed here
    measures on its own, as it always did.
    """
    nulls: List[str] = []
    extremes: List[str] = []
    moments: List[str] = []
    for name, config in entries:
        kind = config.get("type") or name
        if kind == "null_rate":
            nulls += _entry_columns(config, "columns") or adapter.get_columns()
        elif kind in ("range", "freshness"):
            extremes += _entry_columns(config, "column")
        elif kind == "prediction_contract":
            extremes += _entry_columns(config, "column")
            nulls += _entry_columns(config, "column")
        elif kind == "anomaly_detection":
            moments += _entry_columns(config, "columns")
            nulls += _entry_columns(config, "columns")
    return nulls, extremes, moments


def series_columns(entries: List[Any]) -> List[str]:
    """The columns ``anomaly_detection`` entries watch: the history keeps their metrics."""
    columns: List[str] = []
    for name, config in entries:
        if (config.get("type") or name) == "anomaly_detection":
            columns += _entry_columns(config, "columns")
    return list(dict.fromkeys(columns))


#: Set to ``True`` on a Spark frame that must not be cached: a stream micro-batch Spark
#: cannot cache (``MicroBatchSink``) fails every check that reads it cached.
NO_CACHE_ATTR = "_ducta_no_cache"


@contextmanager
def measured_once(df: Any, adapter: DFAdapter, entries: List[Any]) -> Iterator[None]:
    """Run the checks of *entries* against *df* reading it as few times as possible.

    Every check is at least one Spark action, and an uncached frame re-runs its whole
    lineage for each: 7 checks were 20+ jobs, each reading the sources again. A Spark
    frame not already cached (``ducta quality run``, a node's inputs, a direct call;
    a pipeline caches each node's output itself) is persisted for the checks and
    released after them; then the cheap measurements are taken in one job.
    """
    held = False
    if adapter.engine == "spark" and len(entries) >= 2 and not getattr(df, NO_CACHE_ATTR, False):
        try:
            if not df.is_cached:
                df.persist()
                held = True
        except Exception as e:  # noqa: BLE001 — an optimization: the checks still run
            logger.debug("Could not persist the frame for its checks: {}", e)
    try:
        if entries:
            adapter.prefetch(*metric_needs(entries, adapter))
        yield
    finally:
        if held:
            try:
                df.unpersist()
            except Exception as e:  # noqa: BLE001 — releasing a cache must not fail the run
                logger.debug("Could not release the frame after its checks: {}", e)
