"""Stopping a stream while it starts leaves no query running.

Regressions for the 2026-10-24 review of ``ducta.stream``.

Each class pins one defect that was reproduced before it was fixed. Queries are
fakes (anything with ``isActive``/``stop``/``awaitTermination``), so the manager
runs without a JVM.
"""

from __future__ import annotations

import threading
import time

from tests.stream.stream_config_support import (
    NODE,
    context,  # noqa: F401 — pytest fixture that `manager` requests
    manager,  # noqa: F401 — pytest fixtures, used by name
)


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


def _slow_start(started, gate=None, delay=0.5):
    def start(node_config, execution_id, pipeline_name):
        if gate is not None:
            gate.set()
        time.sleep(delay)  # Spark's .start() takes a while
        query = FakeQuery(f"{pipeline_name}_{node_config['name']}")
        started.append(query)
        return query

    return start


class TestStopDuringStartup:
    def test_query_started_after_stop_is_stopped_not_orphaned(self, manager):
        started, gate = [], threading.Event()
        manager.query_manager.create_and_start_query = _slow_start(started, gate)
        eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [NODE]})
        assert gate.wait(2)
        manager.stop_pipeline(eid)
        assert manager.wait_for_pipeline_done(eid, timeout=3)
        time.sleep(0.8)  # let the in-flight start finish

        assert started and not started[0].isActive()
        status = manager.get_pipeline_status(eid, force_refresh=True)
        assert status["status"] == "stopped"
        assert status["total_queries"] == 0

    def test_restart_refused_once_the_execution_is_stopped(self, manager):
        started = []
        manager.query_manager.create_and_start_query = _slow_start(started, delay=0)
        eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [NODE]})
        assert manager.wait_for_pipeline_started(eid, timeout=3)
        manager.stop_pipeline(eid)

        assert manager.restart_node(eid, "n") is False
        assert len(started) == 1  # nothing new was started

    def test_restart_clears_the_error_of_the_node_it_fixed(self, manager):
        started = []
        manager.query_manager.create_and_start_query = _slow_start(started, delay=0)
        eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [NODE]})
        assert manager.wait_for_pipeline_started(eid, timeout=3)
        manager._handle_node_execution_error(eid, "n", "boom")

        assert manager.restart_node(eid, "n") is True
        status = manager.get_pipeline_status(eid, force_refresh=True)
        assert status["error"] is None
        assert status["status"] == "running"


class TestLiveQueriesNotStatus:
    def _stopped_with_live_query(self, manager):
        """A "stopped" execution whose stop failed for its query."""
        manager.query_manager.create_and_start_query = _slow_start([], delay=0)
        eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [NODE]})
        assert manager.wait_for_pipeline_started(eid, timeout=3)
        with manager._lock:
            manager._running_pipelines[eid]["status"] = "stopped"
            return eid, manager._running_pipelines[eid]["queries"]["n"]

    def test_clear_refuses_while_a_stopped_execution_still_runs(self, manager, tmp_path):
        _, query = self._stopped_with_live_query(manager)
        offsets = tmp_path / "dev" / "streaming_checkpoints" / "p" / "n" / "offsets"
        offsets.mkdir(parents=True)

        result = manager.clear_pipeline_checkpoints("p")

        assert result["status"] == "error"
        assert offsets.exists() and query.isActive()

    def test_shutdown_stops_a_query_a_stopped_execution_still_holds(self, manager):
        _, query = self._stopped_with_live_query(manager)
        manager.shutdown()
        assert not query.isActive()
