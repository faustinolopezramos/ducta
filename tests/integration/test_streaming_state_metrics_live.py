"""Stateful stream metrics and joins on a real Spark session.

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


def test_a_windowed_aggregation_reports_its_state(spark, tmp_path):
    from pyspark.sql import functions as F

    manager = _manager(spark, tmp_path)
    manager.query_manager.transformation_registry.register(
        "agg",
        lambda df: df.groupBy(F.window("timestamp", "2 seconds"))
        .agg(F.count("*").alias("n"))
        .select(F.col("window.start").alias("start"), "n"),
    )
    node = _node(
        tmp_path,
        "agg",
        "agg",
        watermark={"column": "timestamp", "delay": "1 second"},
        shuffle_partitions=2,
    )
    eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [node]})
    try:
        assert manager.wait_for_pipeline_started(eid, 90)

        def state():
            return derive_node_state("agg", manager.get_pipeline_status(eid, True))

        # A batch with rows (the rate source's first one is empty) and a state.
        assert _wait(lambda: (state().state_rows or 0) > 0 and (state().last_batch_id or 0) >= 3)
        current = state()
        assert current.state_memory_bytes and current.late_rows_dropped is not None
        assert current.watermark > "1970"  # the epoch until the first window closes
    finally:
        manager.shutdown(20)
    totals = summarize(Path(manager.get_pipeline_status(eid)["journal_dir"]))["agg"]
    assert totals["state_rows"] is not None and totals["watermark"]


def test_a_join_in_the_transform_shows_both_sources(spark, tmp_path):
    from pyspark.sql import functions as F

    def join(df):
        other = (
            df.sparkSession.readStream.format("rate")
            .option("rowsPerSecond", 10)
            .load()
            .withWatermark("timestamp", "5 seconds")
            .select(F.col("value").alias("v2"), F.col("timestamp").alias("t2"))
        )
        return df.join(
            other,
            F.expr(
                "value = v2 AND t2 BETWEEN timestamp - interval 5 seconds "
                "AND timestamp + interval 5 seconds"
            ),
        )

    manager = _manager(spark, tmp_path)
    manager.query_manager.transformation_registry.register("join", join)
    node = _node(
        tmp_path, "joined", "join", watermark={"column": "timestamp", "delay": "5 seconds"}
    )
    eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [node]})
    try:
        assert manager.wait_for_pipeline_started(eid, 90)
        assert _wait(
            lambda: len(
                derive_node_state("joined", manager.get_pipeline_status(eid, True)).sources or []
            )
            == 2
        )
    finally:
        manager.shutdown(20)
