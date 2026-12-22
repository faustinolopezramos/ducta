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

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from loguru import logger


class RunReporter:
    """The base reporter: one log line where the console would print."""

    def is_compact(self) -> bool:
        """Whether the CLI's compact view is on (the engine then prints less)."""
        return False

    def node_started(self, node: str) -> None:
        logger.info("Starting execution of node: {}", node)

    def node_completed(
        self, node: str, duration: float, outputs: Optional[List[Tuple[str, Optional[int]]]]
    ) -> None:
        logger.info("Node '{}' completed successfully", node)

    def node_failed(self, node: str, error: Exception) -> None:
        logger.error("Node '{}' failed: {}", node, error)

    def section(self, kind: str, title: str, subtitle: Optional[str] = None) -> None:
        """A banner between the phases of a run (schema, summary…)."""

    def schema(self, node: str, df: Any, is_spark: bool) -> None:
        """The schema of a node's result."""

    def output_saved(self, node: str) -> None:
        logger.info("Output saved successfully for node '{}'", node)

    def run_summary(
        self, nodes: Sequence[Tuple[str, str, float, List[Tuple[str, Optional[int]]]]]
    ) -> None:
        """One line per node, in the order they ran: ``(node, status, seconds, outputs)``."""
        for node, status, seconds, outputs in nodes:
            written = ", ".join(
                f"{name} {rows:,} rows" if rows is not None else name for name, rows in outputs
            )
            logger.info("{} {} {:.2f}s {}", status, node, seconds, written)

    def models_registered(self, entries: Sequence[Dict[str, Any]]) -> None:
        """One line per model version a training node registered (or found unchanged)."""
        for entry in entries:
            logger.info(describe_registered_model(entry))

    def quality_report(self, report: Any) -> bool:
        """Show *report* the reporter's way; False leaves it to the quality engine."""
        return False

    def quality_summary(self, reports: Sequence[Any]) -> bool:
        """Show *reports* the reporter's way; False leaves it to the quality engine."""
        return False


def describe_registered_model(entry: Dict[str, Any]) -> str:
    """``Model churn-model v2 → production · val_auc 0.935`` for one registration."""
    name, version = entry.get("name"), entry.get("version")
    if entry.get("unchanged"):
        where = f"unchanged: same artifact as v{version}"
    elif entry.get("promoted_to"):
        where = f"→ {entry['promoted_to']}"
    elif entry.get("promotion_refused"):
        where = f"staging (not promoted: {entry['promotion_refused']})"
    else:
        where = "registered"
    metrics = entry.get("metrics") or {}
    usual = ("val_auc", "val_f1", "val_rmse", "val_mae", "val_r2", "val_accuracy")
    validation = sorted(
        (k for k in metrics if k.startswith("val_")),
        key=lambda k: usual.index(k) if k in usual else len(usual),
    )
    shown = validation[:2] or list(metrics)[:2]
    scores = " · ".join(f"{k} {float(metrics[k]):.3f}" for k in shown)
    return f"Model {name} v{version} {where}" + (f" · {scores}" if scores else "")


_reporter: RunReporter = RunReporter()


def get_reporter() -> RunReporter:
    """The reporter runs report their progress to (the base one until ``set_reporter``)."""
    return _reporter


def set_reporter(reporter: Optional[RunReporter]) -> RunReporter:
    """Install *reporter* (None: the base one) and return the one it replaces."""
    global _reporter
    previous, _reporter = _reporter, reporter or RunReporter()
    return previous
