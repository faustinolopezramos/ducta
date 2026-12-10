"""The run summary names skipped nodes and the errors a gate let through."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from ducta.console import execution
from ducta.console.commands.profile_cmds import input_file_format
from ducta.console.core import ExitCode
from ducta.console.parser import UnifiedArgumentParser
from ducta.core.errors import ConfigurationError, PipelineNotFoundError
from ducta.core.execution.coordinator import ParallelCoordinator
from ducta.core.execution.quality import QualityCheckExecutor
from ducta.core.execution.state import ThreadSafeExecutionState
from ducta.core.executors.streaming_control import require_streaming_pipeline


def test_the_summary_lists_a_skipped_node():
    state = ThreadSafeExecutionState(["extract", "transform", "load"], {})
    state.mark_completed("extract", {"status": "success", "start_time": 1.0, "end_time": 2.0})
    state.mark_gate_blocked(
        "transform", {"status": "gate_blocked", "start_time": 2.0, "end_time": 3.0}
    )
    state.mark_skipped("load", "upstream quality gate blocked at 'transform'")
    coordinator = ParallelCoordinator.__new__(ParallelCoordinator)
    coordinator.context = SimpleNamespace(_output_fingerprints={})
    rows = coordinator._summary_rows(state)
    assert [(name, status) for name, status, _, _ in rows] == [
        ("extract", "success"),
        ("transform", "gate_blocked"),
        ("load", "skipped"),
    ]


class _Ctx:
    nodes_config: dict = {}

    def __init__(self, out: str) -> None:
        self.global_config = {"output_path": out}


def _warnings(tmp_path, dq) -> str:
    from loguru import logger

    messages = []
    logger.enable("ducta")  # a library: Ducta's logging is off until a CLI turns it on
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        QualityCheckExecutor(_Ctx(str(tmp_path))).run_dq_checks(
            pd.DataFrame({"id": [1, 2, 3]}), {"data_quality": dq}, "n"
        )
    finally:
        logger.remove(sink)
        logger.disable("ducta")
    return "".join(messages)


def test_a_failed_warning_check_does_not_suggest_fail_fast(tmp_path):
    text = _warnings(tmp_path, {"checks": {"row_count": {"min": 1000, "severity": "warning"}}})
    assert "warning severity only" in text and "fail_fast" not in text


def test_errors_a_gate_lets_through_are_named(tmp_path):
    text = _warnings(
        tmp_path,
        {
            "checks": {"row_count": {"min": 1000}},
            "quality_gate": {"max_errors": 0, "behavior": "warn_only"},
        },
    )
    assert "the quality gate lets through" in text and "fail_fast" not in text
