"""The certificate of a hybrid run waits for its stream phase.

Regressions for the 2026-11-12 review of ducta.stream (no Spark needed).

The micro-batch writes are tested on a real session in
tests/integration/test_streaming_review_2026_11_12_live.py.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, Dict, List


def _finished(run_id: str = "run-1", status: str = "completed") -> Dict[str, Any]:
    return {
        "kind": "finished",
        "run_id": run_id,
        "status": status,
        "error": None if status == "completed" else "boom",
        "nodes": {"enrich": {"state": "completed", "sink": "silver.orders"}},
    }


def test_the_hybrid_executor_listens_to_its_streams(monkeypatch):
    from ducta.core.executors import hybrid as hybrid_mod

    recorded, finished, heard = [], [], []
    monkeypatch.setattr(
        "ducta.core.executors.streaming.record_stream_outcome",
        lambda context, event: recorded.append(event["run_id"]),
    )
    executor = SimpleNamespace(context=object(), on_finished=finished.append, event_listeners=[])
    executor.event_listeners.append(heard.append)
    hybrid_mod.HybridExecutor._on_stream_event(executor, _finished())
    assert recorded == ["run-1"]  # the stream nodes reach the ledger
    assert [e["run_id"] for e in finished] == ["run-1"]  # the facade can seal
    assert heard and heard[0]["kind"] == "finished"


class _Facade:
    """The facade's hand-over state, without a project behind it."""

    def __init__(self) -> None:
        self._hybrid_runs: Dict[str, Dict[str, Any]] = {}
        self._hybrid_lock = threading.Lock()
        self.sealed: List[Dict[str, Any]] = []

    def _emit_run_certificate(self, **kwargs: Any):
        self.sealed.append(kwargs)
        return "cert.json", None

    def register(self, run_id: str = "run-1") -> None:
        self._hybrid_runs[run_id] = {
            "state": "running",
            "event": None,
            "pipeline": "orders",
            "started_at": "t0",
            "run_window": (None, None),
        }


def _result(ok: bool = True, streams: bool = True):
    return SimpleNamespace(
        ok=ok, streaming_execution_ids=["s1"] if streams else [], mlops_run_id=None
    )


def _methods():
    from ducta.core.executors.facade import PipelineExecutor

    return PipelineExecutor._hybrid_handover, PipelineExecutor._on_hybrid_stream_finished


def test_a_running_stream_phase_defers_the_certificate_until_it_ends():
    handover, on_finished = _methods()
    facade = _Facade()
    facade.register()
    assert handover(facade, "run-1", _result()) == (True, None)
    assert facade.sealed == []
    on_finished(facade, _finished())
    (sealed,) = facade.sealed
    assert (sealed["run_id"], sealed["status"]) == ("run-1", "success")


def test_a_stream_that_ended_before_the_handover_is_sealed_by_run_pipeline():
    handover, on_finished = _methods()
    facade = _Facade()
    facade.register()
    on_finished(facade, _finished(status="failed"))  # early: only kept
    assert facade.sealed == []
    deferred, event = handover(facade, "run-1", _result())
    assert deferred is False and event["status"] == "failed"
    assert "run-1" not in facade._hybrid_runs


def test_a_failed_batch_phase_is_not_sealed_as_a_success_by_its_stopped_streams():
    handover, on_finished = _methods()
    facade = _Facade()
    facade.register()
    on_finished(facade, _finished(status="stopped"))  # the failure stopped them
    deferred, _event = handover(facade, "run-1", _result(ok=False))
    assert deferred is False and facade.sealed == []  # run_pipeline seals it, failed
