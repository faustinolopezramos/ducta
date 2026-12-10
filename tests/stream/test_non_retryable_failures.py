"""A query that fails in a way a restart cannot fix is failed at once, with a hint.

Before: a state that no longer matches the node's logic, or a MERGE batch with a
repeated key, was restarted ``streaming_restart_max_attempts`` times from the same
checkpoint, failed the same way every time, and ended with Spark's raw trace.
"""

from __future__ import annotations

import time

from ducta.stream.health import hint_for, is_retryable
from tests.stream.stream_restart_support import (
    _start,
    make_manager,  # noqa: F401 — pytest fixtures, used by name
)

STATE_ERROR = (
    "Job aborted due to stage failure: org.apache.spark.sql.execution.streaming.state."
    "StateSchemaNotCompatible: Provided schema doesn't match to the schema for existing state!"
)
MERGE_ERROR = (
    "ducta.gate.exceptions.WriteOperationError: MERGE into /t: 3 key(s) appear more than "
    "once in the incoming batch, so the merge is ambiguous"
)


def _wait(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestClassification:
    def test_a_lost_broker_is_worth_a_restart(self):
        assert is_retryable("org.apache.kafka.common.errors.TimeoutException: broker gone")
        assert is_retryable("[DELTA_SCHEMA_CHANGED] restart the query")

    def test_state_merge_config_and_parse_failures_are_not(self):
        for error in (
            STATE_ERROR,
            MERGE_ERROR,
            "pyspark.errors.exceptions.captured.AnalysisException: [UNRESOLVED_COLUMN] x",
            "ducta.check.core.QualityConfigError: severity 'warnig'",
            "[MALFORMED_RECORD_IN_PARSING] Malformed records are detected in record parsing",
        ):
            assert not is_retryable(error), error

    def test_the_hint_says_what_to_do(self):
        assert "ducta stream reset -p p --node n" in hint_for(STATE_ERROR, "p", "n")
        assert "merge.dedupe_order_by" in hint_for(MERGE_ERROR, "p", "n")
        # gate's own message already says it: not twice
        assert hint_for(MERGE_ERROR + " or set merge.dedupe_order_by", "p", "n") is None
        assert "on_malformed" in hint_for("MALFORMED_RECORD_IN_PARSING", "p", "n")
        assert hint_for("something else", "p", "n") is None


class TestSupervision:
    def test_a_state_mismatch_fails_the_node_without_restarting_it(self, make_manager):
        mgr = make_manager(streaming_restart_max_attempts=3)
        eid = _start(mgr)
        mgr.started[0].die(STATE_ERROR)

        assert mgr.wait_for_pipeline_done(eid, timeout=5)
        assert len(mgr.started) == 1  # never started again
        status = mgr.get_pipeline_status(eid, force_refresh=True)
        reason = status["failed_nodes"]["n"]
        assert reason.startswith("failed (not restarted: the same error would repeat)")
        assert "ducta stream reset -p p --node n" in reason
        assert status["restarts"]["n"]["gave_up"] and not status["restarts"]["n"]["retryable"]
        kinds = [e["kind"] for e in mgr.events]
        assert "stream_restarted" not in kinds

    def test_a_transient_failure_is_still_restarted(self, make_manager):
        mgr = make_manager(streaming_restart_max_attempts=3)
        _start(mgr)
        mgr.started[0].die("broker went away")
        assert _wait(lambda: len(mgr.started) == 2)
