"""Regression test: a sync-mode streaming pipeline must emit a Run Certificate.

Before the fix, `run_pipeline` returned early for *any* execution_mode when
pipeline_type == STREAMING, reasoning that streaming runs "return before
completion" — true for async mode, but StreamingExecutor.execute(...,
execution_mode="sync") actually blocks until the stream stops and shuts
itself down before returning, i.e. it IS a terminating run like batch/ml/hybrid.
"""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

from ducta.core.executors.facade import PipelineExecutor
from ducta.core.results import RunStatus
from ducta.core.settings import CoreSettings
from ducta.stream.constants import PipelineType


def _executor(pipeline_type: str, execution_id: str = "exec-1") -> PipelineExecutor:
    executor = PipelineExecutor.__new__(PipelineExecutor)
    executor.context = MagicMock()
    executor.context.global_config = {"preflight_enabled": False}
    # __new__ bypasses __init__, so resolve the settings the executor now
    # expects to have been resolved once at construction time.
    executor.settings = CoreSettings.from_context(executor.context)

    fake_batch = MagicMock()
    fake_batch.get_pipeline_config.return_value = {"type": pipeline_type}
    executor._batch_executor = fake_batch

    fake_streaming = MagicMock()
    fake_streaming.execute.return_value = execution_id
    executor._streaming_executor = fake_streaming
    executor._async_stream_runs = {}
    # A stream run holds its run lock until it ends (see _hold_stream_lock).
    executor._hybrid_lock = threading.Lock()
    executor._stream_locks = {}

    # `_emit_run_certificate` returns (path, reason_not_written); the caller
    # unpacks it, so a bare MagicMock would fail to iterate.
    executor._emit_run_certificate = MagicMock(return_value=("cert.json", None))
    executor._record_chain_state = MagicMock()
    return executor


class TestStreamingCertificateEmission:
    def test_sync_mode_emits_a_certificate(self):
        executor = _executor(PipelineType.STREAMING.value)

        result = executor.run_pipeline("stream1", execution_mode="sync")

        assert result.streaming_execution_ids == ["exec-1"]
        assert result.ok
        executor._emit_run_certificate.assert_called_once()
        call_kwargs = executor._emit_run_certificate.call_args.kwargs
        assert call_kwargs["status"] == "success"

    def test_async_mode_returns_early_without_a_certificate(self):
        executor = _executor(PipelineType.STREAMING.value)

        result = executor.run_pipeline("stream1", execution_mode="async")

        # Still running, so not a terminal outcome — and therefore not ok.
        assert result.streaming_execution_ids == ["exec-1"]
        assert result.status is RunStatus.RUNNING
        assert not result.ok
        executor._emit_run_certificate.assert_not_called()

    def test_sync_mode_failure_is_reflected_in_certificate_status(self):
        executor = _executor(PipelineType.STREAMING.value)
        executor._streaming_executor.execute.side_effect = RuntimeError("stream crashed")

        try:
            executor.run_pipeline("stream1", execution_mode="sync")
        except RuntimeError:
            pass

        executor._emit_run_certificate.assert_called_once()
        call_kwargs = executor._emit_run_certificate.call_args.kwargs
        assert call_kwargs["status"] == "failed"
        assert "stream crashed" in call_kwargs["error"]


def _interrupted(executor: PipelineExecutor, *, live: bool) -> None:
    """Ctrl+C while ``--mode sync`` waits for the stream, which is still running if *live*."""
    executor._streaming_executor.execute.side_effect = KeyboardInterrupt()
    executor._streaming_executor.streaming_manager.is_run_live.return_value = live
    try:
        executor.run_pipeline("stream1", execution_mode="sync")
    except KeyboardInterrupt:
        pass
    else:  # pragma: no cover - the interrupt must reach the CLI, which stops the stream
        raise AssertionError("the interrupt was swallowed")


class TestInterruptedSyncStream:
    """Stopping a synchronous stream is how it ends: it was certified "failed", no node."""

    def test_a_running_stream_is_certified_when_it_ends_not_at_the_interrupt(self):
        executor = _executor(PipelineType.STREAMING.value)

        _interrupted(executor, live=True)

        executor._emit_run_certificate.assert_not_called()
        (run_id,) = executor._async_stream_runs
        assert run_id in executor._stream_locks  # still writing its sinks

        executor._seal_async_stream({"run_id": run_id, "status": "stopped", "nodes": {}})

        kwargs = executor._emit_run_certificate.call_args.kwargs
        assert kwargs["status"] == "success"
        assert kwargs["error"] is None
        assert not executor._stream_locks

    def test_a_stop_after_a_node_failed_is_certified_failed(self):
        executor = _executor(PipelineType.STREAMING.value)
        _interrupted(executor, live=True)
        (run_id,) = executor._async_stream_runs

        executor._seal_async_stream(
            {
                "run_id": run_id,
                "status": "partial_failure",
                "nodes": {"clean": {"state": "failed", "error": "boom"}},
            }
        )

        assert executor._emit_run_certificate.call_args.kwargs["status"] == "failed"

    def test_interrupted_before_the_stream_ran_is_still_an_interrupted_failure(self):
        executor = _executor(PipelineType.STREAMING.value)

        _interrupted(executor, live=False)

        kwargs = executor._emit_run_certificate.call_args.kwargs
        assert kwargs["status"] == "failed"
        assert "run interrupted (KeyboardInterrupt)" in kwargs["error"]
        assert not executor._async_stream_runs
        assert not executor._stream_locks

    def test_an_interrupted_batch_run_is_still_failed(self):
        executor = _executor(PipelineType.BATCH.value)
        executor._batch_executor.get_pipeline_config.return_value = {
            "type": PipelineType.BATCH.value,
            "requires_dates": False,
        }
        executor._batch_executor.execute.side_effect = KeyboardInterrupt()
        executor._streaming_executor.streaming_manager.is_run_live.return_value = True

        try:
            executor.run_pipeline("batch1", execution_mode="sync")
        except KeyboardInterrupt:
            pass

        kwargs = executor._emit_run_certificate.call_args.kwargs
        assert kwargs["status"] == "failed"
        assert not executor._async_stream_runs
