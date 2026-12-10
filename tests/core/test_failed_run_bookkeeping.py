"""Skips survive a failing run; a node cancelled during retry backoff says so."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from loguru import logger

from ducta.core.errors import PipelineExecutionError
from ducta.core.execution.runner import NodeExecutor
from ducta.core.ledger import RunLedger, ledger_for
from ducta.gate.exceptions import MissingDependencyError
from ducta.setting.dependency_inference import extract_input_keys


class TestSkipsSurviveAFailingRun:
    """`gate_blocked`/`skipped` were assigned after the try/finally.

    `coordinate`/`cleanup` raise on any node failure, so on exactly the runs
    where "which branch was skipped" matters most, both dicts stayed empty and
    the CLI/API reported a bare failure that mentioned neither the gate nor the
    skipped branch.
    """

    @staticmethod
    def _executor() -> NodeExecutor:
        ctx = MagicMock()
        ctx.nodes_config = {"a": {}, "b": {}}
        ctx.is_ml_layer = False
        ctx.global_config = {}
        return NodeExecutor(
            ctx, input_loader=MagicMock(), output_manager=MagicMock(), max_workers=2
        )

    def test_a_skipped_node_is_reported_even_though_another_node_failed(self):
        node_executor = self._executor()

        def fake_exec(node_name, start, end, ml_info):
            if node_name == "a":
                raise MissingDependencyError("Node 'a' has missing input(s): ds1")
            raise RuntimeError("boom in b")

        node_executor._coordinator._execute_single_node = fake_exec

        with pytest.raises(PipelineExecutionError):
            node_executor.execute_nodes_parallel(
                ["a", "b"], {"a": {}, "b": {}}, {"a": set(), "b": set()}, "d1", "d2", {}
            )

        assert "a" in node_executor.skipped
        assert "missing inputs" in node_executor.skipped["a"]


class TestCancelledDuringBackoff:
    def test_a_node_cancelled_while_waiting_to_retry_reports_the_cancellation(self):
        from types import SimpleNamespace

        from ducta.core.errors import NodeCancelledError
        from ducta.core.execution.cancellation import cancel_node

        context = SimpleNamespace()
        attempts = []

        def flaky():
            attempts.append(1)
            cancel_node(context, "n")  # cancelled (timed out) right after the failure
            raise ConnectionError("Connection refused")

        node = SimpleNamespace(context=context)
        with pytest.raises(NodeCancelledError) as caught:
            NodeExecutor._execute_with_retries(node, SimpleNamespace(execute=flaky), "n", 3)
        assert isinstance(caught.value.__cause__, ConnectionError)
        assert attempts == [1]  # no retry after the cancellation

    def test_a_transient_error_without_cancellation_is_raised_as_it_was(self):
        from types import SimpleNamespace

        node = SimpleNamespace(context=SimpleNamespace())

        def broken():
            raise ValueError("bad input")

        with pytest.raises(ValueError), patch("time.sleep"):
            NodeExecutor._execute_with_retries(node, SimpleNamespace(execute=broken), "n", 1)
