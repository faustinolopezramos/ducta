"""Stream restarts, the health check interval and Spark-wrapped errors.

The stream's second step (2026-11-16 review), on fakes without a JVM.

F1 automatic restarts, F2 stateful/source metrics, F3 sink compatibility and the
plan's state warning, F4 the sources Spark really reads. The same on a real Spark
session: tests/integration/test_streaming_review_2026_11_16_live.py.
"""

from __future__ import annotations

import time
from typing import List

from ducta.stream.journal import StreamRunJournal, summarize
from ducta.stream.node_state import derive_node_state
from ducta.stream.pipeline_manager import StreamingPipelineManager
from tests.stream.stream_restart_support import (
    _start,
    make_manager,  # noqa: F401 — pytest fixtures, used by name
)


def _wait(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _kinds(mgr) -> List[str]:
    return [e["kind"] for e in mgr.events]


class TestRestarts:
    def test_a_failed_query_is_restarted_and_streams_on(self, make_manager):
        mgr = make_manager()
        eid = _start(mgr)
        mgr.started[0].die("broker went away")

        assert _wait(lambda: len(mgr.started) == 2)
        assert _wait(lambda: "stream_restarted" in _kinds(mgr))
        status = mgr.get_pipeline_status(eid, force_refresh=True)
        assert status["query_statuses"]["n"]["isActive"]
        assert status["restarts"]["n"]["attempts"] == 1
        assert not mgr.wait_for_pipeline_done(eid, timeout=0.2)  # still running
        assert "stream_failed" not in _kinds(mgr)
        restart = next(e for e in mgr.events if e["kind"] == "stream_restarted")
        assert restart["node"] == "n" and restart["started"] and "broker" in restart["error"]

    def test_it_gives_up_after_the_last_attempt(self, make_manager):
        mgr = make_manager(streaming_restart_max_attempts=2)
        eid = _start(mgr)
        for attempt in range(3):
            assert _wait(lambda: len(mgr.started) == attempt + 1)  # noqa: B023 — _wait calls the lambda before the next attempt
            mgr.started[-1].die("poison record")

        assert mgr.wait_for_pipeline_done(eid, timeout=5)
        status = mgr.get_pipeline_status(eid, force_refresh=True)
        assert len(mgr.started) == 3  # the first start and two restarts
        assert "gave up after 2 restart(s): poison record" in status["failed_nodes"]["n"]
        assert status["status"] == "error"
        assert derive_node_state("n", status).state == "failed"
        assert _kinds(mgr).count("stream_restarted") == 2
        assert "stream_failed" in _kinds(mgr)

    def test_the_backoff_doubles_and_is_capped(self, make_manager):
        mgr = make_manager(streaming_restart_backoff_seconds=10)
        assert [mgr._restart_delay(n) for n in range(7)] == [10, 20, 40, 80, 160, 300, 300]

    def test_restarts_can_be_turned_off(self, make_manager):
        mgr = make_manager(streaming_restart_max_attempts=0)
        eid = _start(mgr)
        mgr.started[0].die()
        assert mgr.wait_for_pipeline_done(eid, timeout=5)
        assert len(mgr.started) == 1
        assert mgr.get_pipeline_status(eid)["status"] == "error"

    def test_a_query_that_ends_cleanly_is_not_restarted(self, make_manager):
        mgr = make_manager()
        eid = _start(mgr)
        mgr.started[0].stop()  # an available_now query that finished its backlog
        assert mgr.wait_for_pipeline_done(eid, timeout=5)
        assert len(mgr.started) == 1
        assert mgr.get_pipeline_status(eid)["status"] == "completed"

    def test_a_stop_cancels_a_scheduled_restart(self, make_manager):
        mgr = make_manager(streaming_restart_backoff_seconds=30)
        eid = _start(mgr)
        mgr.started[0].die()
        assert _wait(lambda: mgr._restart_pending(eid))
        status = mgr.get_pipeline_status(eid, force_refresh=True)
        state = derive_node_state("n", status)
        assert state.state == "restarting" and state.next_restart_in_seconds > 20
        assert mgr.is_query_active(eid)  # its checkpoint is not free to clear
        assert mgr.clear_pipeline_checkpoints("p")["status"] == "error"

        mgr.stop_pipeline(eid)
        time.sleep(0.2)
        assert len(mgr.started) == 1
        assert not mgr._restart_pending(eid)
        assert derive_node_state("n", mgr.get_pipeline_status(eid, True)).state != "restarting"

    def test_a_restart_that_cannot_start_counts_as_an_attempt(self, make_manager):
        mgr = make_manager(streaming_restart_max_attempts=2, streaming_node_start_retries=1)
        eid = _start(mgr)
        mgr.fail_starts = 5  # every restart fails to start
        mgr.started[0].die()
        assert mgr.wait_for_pipeline_done(eid, timeout=5)
        status = mgr.get_pipeline_status(eid, force_refresh=True)
        assert "gave up after 2 restart(s)" in status["failed_nodes"]["n"]
        restarts = [e for e in mgr.events if e["kind"] == "stream_restarted"]
        assert [e["started"] for e in restarts] == [False, False]

    def test_a_stable_query_starts_its_count_again(self, make_manager, monkeypatch):
        mgr = make_manager()
        eid = _start(mgr)
        mgr.started[0].die()
        assert _wait(lambda: len(mgr.started) == 2)
        assert _wait(lambda: (mgr.get_pipeline_status(eid, True).get("restarts") or {}).get("n"))
        monkeypatch.setattr(StreamingPipelineManager, "RESTART_RESET_SECONDS", 0.0)
        assert _wait(lambda: not (mgr.get_pipeline_status(eid, True).get("restarts") or {}))

    def test_the_journal_counts_the_restarts(self, tmp_path):
        run = StreamRunJournal(str(tmp_path), "p", "r", "e", ["n"])
        run.record("progress", {"node": "n", "batch_id": 0, "rows": 5})
        run.record("restart", {"node": "n", "attempt": 1, "started": True, "error": "x"})
        run.record("restart", {"node": "n", "attempt": 2, "started": True, "error": "x"})
        totals = summarize(run.dir)["n"]
        assert totals["restarts"] == 2 and totals["batches"] == 1


def test_a_health_interval_of_zero_turns_the_check_off(make_manager):
    # Documented as "0 turns the check off"; `or 30.0` used to make it 30 seconds.
    mgr = make_manager(streaming_health_interval_seconds=0)
    _start(mgr)
    assert mgr.health_interval_seconds == 0 and mgr._health_thread is None


def test_a_spark_wrapped_python_error_keeps_its_python_line():
    from ducta.stream.pipeline_manager import short_error

    wrapped = (
        "Job aborted due to stage failure: Task 0 in stage 3.0 failed 1 times\n"
        + "\tat org.apache.spark.scheduler.Task.run(Task.scala:141)\n" * 40
        + '  File "t.py", line 19, in boom\n    raise ValueError("poison record 5")\n'
        "ValueError: poison record 5\n\tat org.apache.spark.api.python.X(X.scala:1)\n"
        "org.apache.spark.SparkException: inner\n"
    )
    text = short_error(wrapped)
    assert text.startswith("ValueError: poison record 5 (Job aborted") and len(text) <= 500
    assert short_error("plain failure") == "plain failure"
