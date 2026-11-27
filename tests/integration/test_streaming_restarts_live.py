"""Stream restarts on a real Spark session.

The stream's second step (2026-11-16 review) on a real Spark session.

T1 a query that dies while running is restarted (and given up on when the failure
is deterministic); T2 a windowed aggregation reports its watermark and state; T3 a
join written in the transform shows the sources Spark really reads. Before the
change: T1 left the node dead for good, T2/T3 kept none of it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ducta.stream.journal import summarize
from ducta.stream.node_state import derive_node_state
from tests.integration.stream_restart_support import _manager, _node, _wait

pytestmark = pytest.mark.spark


def test_a_transient_failure_is_restarted_and_the_stream_goes_on(spark, tmp_path):
    from pyspark.sql import functions as F

    flag = tmp_path / "failed_once"

    @F.udf("long")
    def flaky(value):
        if value >= 5 and not flag.exists():  # one failure, as a broker hiccup would be
            flag.touch()
            raise RuntimeError("transient hiccup")
        return value

    manager = _manager(spark, tmp_path)
    manager.query_manager.transformation_registry.register(
        "flaky", lambda df: df.withColumn("value", flaky("value"))
    )
    eid = manager.start_pipeline(
        "p", {"type": "streaming", "nodes": [_node(tmp_path, "n", "flaky")]}
    )
    try:
        assert manager.wait_for_pipeline_started(eid, 90)
        assert _wait(lambda: any(e["kind"] == "stream_restarted" for e in manager.events))
        assert _wait(
            lambda: derive_node_state("n", manager.get_pipeline_status(eid, True)).state == "active"
            and spark.read.parquet(str(tmp_path / "n")).where("value > 20").count() > 0
        )
        status = manager.get_pipeline_status(eid, True)
        assert status["restarts"]["n"]["attempts"] == 1
        assert not status.get("failed_nodes")
    finally:
        manager.shutdown(20)


def test_a_poisoned_record_is_given_up_on(spark, tmp_path):
    from pyspark.sql import functions as F

    @F.udf("long")
    def poison(value):
        if value == 5:
            raise ValueError("poison record 5")
        return value

    manager = _manager(spark, tmp_path, streaming_restart_max_attempts=2)
    manager.query_manager.transformation_registry.register(
        "poison", lambda df: df.withColumn("value", poison("value"))
    )
    eid = manager.start_pipeline(
        "p", {"type": "streaming", "nodes": [_node(tmp_path, "n", "poison")]}
    )
    try:
        assert manager.wait_for_pipeline_done(eid, 180)
        status = manager.get_pipeline_status(eid, True)
        assert "gave up after 2 restart(s)" in status["failed_nodes"]["n"]
        assert "poison record 5" in status["failed_nodes"]["n"]
        kinds = [e["kind"] for e in manager.events]
        assert kinds.count("stream_restarted") == 2 and "stream_failed" in kinds
        totals = summarize(Path(status["journal_dir"]))["n"]
        assert totals["restarts"] == 2
    finally:
        manager.shutdown(20)
