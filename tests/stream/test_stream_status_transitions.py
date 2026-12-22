"""An execution's status changes in one place, by one rule (``_set_status_locked``).

It was assigned in twelve places with no rule: a stop after a node had failed for
good (``fail_on_error``) was journaled as a clean ``stopped``, and ``ducta stream
status`` showed it without its ``!``. On fakes, without a JVM.
"""

from __future__ import annotations

import pytest

from ducta.core.executors.facade import _stream_succeeded
from ducta.stream.journal import find_run, journal_base
from ducta.stream.pipeline_manager import StreamingPipelineManager, _set_status_locked

NODE = {"name": "n", "input": {"format": "rate"}, "output": {"format": "console"}}


class TestTheRule:
    @pytest.mark.parametrize(
        "current, new",
        [
            ("starting", "running"),
            ("running", "partial_failure"),
            ("partial_failure", "running"),  # a restarted node recovered
            ("running", "stopped"),
            ("running", "error"),
            ("partial_failure", "error"),
        ],
    )
    def test_a_running_execution_changes_freely(self, current, new):
        info = {"status": current, "end_time": None}
        assert _set_status_locked(info, new)
        assert info["status"] == new

    @pytest.mark.parametrize("new", ["running", "partial_failure", "stopped", "completed"])
    def test_a_failure_is_never_undone(self, new):
        for failed in ("error", "failed"):
            info = {"status": failed, "end_time": None}
            assert not _set_status_locked(info, new)
            assert info["status"] == failed

    @pytest.mark.parametrize(
        "current, new, changed",
        [
            ("stopped", "completed", False),
            ("stopped", "running", False),
            ("partial_failure", "stopped", False),
            ("completed", "stopped", True),
            ("stopped", "partial_failure", True),
            ("stopped", "error", True),
        ],
    )
    def test_an_ended_execution_only_gets_worse(self, current, new, changed):
        info = {"status": current, "end_time": 1.0}
        assert _set_status_locked(info, new) is changed
        assert info["status"] == (new if changed else current)

    def test_the_error_goes_with_the_status(self):
        info = {"status": "running", "end_time": None, "error": None}
        _set_status_locked(info, "error", "boom")
        assert info["error"] == "boom"
        _set_status_locked(info, "stopped", "later")
        assert info["error"] == "boom"


class FakeQuery:
    def __init__(self, name):
        self.name = name
        self.id = name
        self._active = True
        self.lastProgress = None

    def isActive(self):
        return self._active

    def stop(self):
        self._active = False

    def awaitTermination(self, timeout=None):
        return not self._active

    def exception(self):
        return None


@pytest.fixture
def manager(tmp_path):
    context = {
        "global_config": {"streaming_health_interval_seconds": 0},
        "output_path": str(tmp_path),
        "env": "dev",
    }
    mgr = StreamingPipelineManager(context)
    mgr.query_manager.create_and_start_query = lambda cfg, eid, pipeline: FakeQuery(
        f"{pipeline}_{cfg['name']}_{eid}"
    )
    events = []
    mgr.add_listener(events.append)
    mgr.events = events
    yield mgr
    mgr.shutdown()


def _start(manager, run_id="run-1"):
    eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [NODE]}, run_id=run_id)
    assert manager.wait_for_pipeline_started(eid, timeout=5)
    return eid


def _finished(manager):
    return next(e for e in manager.events if e["kind"] == "finished")


def _journaled(manager, run_id):
    return find_run(journal_base(manager.context), "p", run_id=run_id)


class TestStopping:
    def test_a_clean_stop_is_stopped(self, manager):
        eid = _start(manager)
        assert manager.is_run_live("run-1")

        assert manager.stop_pipeline(eid)

        event = _finished(manager)
        assert event["status"] == "stopped"
        assert _stream_succeeded(event)
        assert not manager.is_run_live("run-1")

    def test_a_stop_after_a_node_failed_for_good_stays_a_failure(self, manager):
        eid = _start(manager)
        with manager._lock:
            manager._running_pipelines[eid]["failed_nodes"] = {"n": "gave up after 3 restart(s)"}

        assert manager.stop_pipeline(eid)

        event = _finished(manager)
        assert event["status"] == "partial_failure"
        assert not _stream_succeeded(event)
        status = manager.get_pipeline_status(eid)
        assert status["status"] == "partial_failure"
        # What `ducta stream status` reads, and marks with "!".
        assert _journaled(manager, "run-1")["status"] == "partial_failure"

    def test_a_stop_keeps_an_error(self, manager):
        eid = _start(manager)
        with manager._lock:
            _set_status_locked(manager._running_pipelines[eid], "error", "boom")

        manager.stop_pipeline(eid)

        assert _finished(manager)["status"] == "error"

    def test_nothing_restarts_once_a_stop_was_asked_even_after_a_failure(self, manager):
        eid = _start(manager)
        with manager._lock:
            manager._running_pipelines[eid]["failed_nodes"] = {"n": "boom"}

        manager.stop_pipeline(eid)

        with manager._lock:
            assert manager._stop_requested_locked(eid)
