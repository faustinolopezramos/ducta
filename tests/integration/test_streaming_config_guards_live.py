"""What the plan now refuses or diverts, on a real Spark session.

Each test was a probe of the stream review of 2026-12-09, failing before the change:
a malformed Kafka message became a row of NULLs; a stream reading a parquet folder
its upstream node writes failed at start; a node whose stateful logic changed was
restarted in vain; resetting only a native file sink's checkpoint made Spark skip
the reprocessed batches. (A MERGE batch with a repeated key: test_delta_merge.py.)
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ducta.stream import StreamingPipelineManager
from ducta.stream.reset import apply_reset, reset_targets
from tests.integration.stream_restart_support import _wait

pytestmark = pytest.mark.spark


def _manager(spark, tmp_path, pipelines=None, **settings):
    context = SimpleNamespace(
        spark=spark,
        output_path=str(tmp_path),
        env="dev",
        global_config={
            "output_path": str(tmp_path),
            "streaming_health_interval_seconds": 0,
            "streaming_restart_backoff_seconds": 0.5,
            "streaming_node_start_retry_delay_seconds": 0.5,
            **settings,
        },
        pipelines_config=pipelines or {},
        nodes_config={},
    )
    return StreamingPipelineManager(context), context


def test_a_malformed_kafka_message_goes_to_quarantine_not_to_the_sink(spark, tmp_path, monkeypatch):
    from pyspark.sql import functions as F

    from ducta.stream.readers import KafkaStreamingReader

    source = tmp_path / "messages"
    source.mkdir()
    (source / "m.txt").write_text(
        '{"id": 1, "amount": 10.5}\nnot json at all\n{"id": "x2", "amount": 3}\n{"id": 3}\n'
    )

    class _Kafka:  # Spark's text source standing in for a broker
        def format(self, _):
            return self

        def option(self, *_):
            return self

        def load(self):
            return (
                spark.readStream.format("text")
                .load(str(source))
                .select(
                    F.lit("k").cast("binary").alias("key"),
                    F.col("value").cast("binary").alias("value"),
                    F.current_timestamp().alias("timestamp"),
                    F.lit("t").alias("topic"),
                    F.lit(0).alias("partition"),
                    F.lit(0).cast("long").alias("offset"),
                )
            )

    monkeypatch.setattr(KafkaStreamingReader, "_spark_read_stream", lambda self: _Kafka())
    manager, _ = _manager(spark, tmp_path)
    node = {
        "name": "n",
        "input": {
            "format": "kafka",
            "options": {"kafka.bootstrap.servers": "b:9092", "subscribe": "t"},
            "parse_json": True,
            "json_schema": "id INT, amount DOUBLE",
        },
        "output": {"format": "parquet", "path": str(tmp_path / "sink")},
        "streaming": {"trigger": {"type": "available_now"}},
    }
    eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [node]})
    try:
        assert manager.wait_for_pipeline_done(eid, 120)
        sink = spark.read.parquet(str(tmp_path / "sink"))
        assert sorted(r["id"] for r in sink.collect()) == [1, 3]
        assert "_ducta_malformed" not in sink.columns and "key" in sink.columns
        quarantine = spark.read.parquet(str(tmp_path / "dev" / "quarantine" / "p" / "n"))
        raw = sorted(r["_ducta_malformed"] for r in quarantine.collect())
        assert raw == ["not json at all", '{"id": "x2", "amount": 3}']
        assert {r["_ducta_reason"] for r in quarantine.collect()} == {"malformed message"}
    finally:
        manager.shutdown(20)


def test_a_file_stream_waits_for_the_folder_its_upstream_writes(spark, tmp_path):
    upstream = {
        "name": "a",
        "input": {"format": "rate", "options": {"rowsPerSecond": 5}},
        "output": {"format": "parquet", "path": str(tmp_path / "a")},
        "streaming": {"trigger": {"type": "processing_time", "interval": "1 second"}},
    }
    chained = {
        "name": "b",
        "input": {
            "format": "file_stream",
            "file_format": "parquet",
            "path": str(tmp_path / "a"),
            "schema": "timestamp TIMESTAMP, value LONG",
        },
        "output": {"format": "parquet", "path": str(tmp_path / "b")},
        "dependencies": ["a"],
        "streaming": {"trigger": {"type": "processing_time", "interval": "1 second"}},
    }
    manager, _ = _manager(spark, tmp_path)
    eid = manager.start_pipeline("p", {"type": "streaming", "nodes": [upstream, chained]})
    try:
        assert manager.wait_for_pipeline_started(eid, 120)
        assert not manager.get_pipeline_status(eid, True).get("failed_nodes")

        def b_has_rows():
            try:
                return spark.read.parquet(str(tmp_path / "b")).count() > 0
            except Exception:  # noqa: BLE001 — not written yet
                return False

        assert _wait(b_has_rows, 90)
    finally:
        manager.shutdown(20)


def _aggregating():
    return {
        "name": "n",
        "input": {"format": "rate", "options": {"rowsPerSecond": 5}},
        "function": {"key": "agg"},
        "output": {"format": "memory"},
        "streaming": {
            "output_mode": "complete",
            "trigger": {"type": "processing_time", "interval": "1 second"},
        },
    }


def test_a_state_change_fails_at_once_with_the_reset_hint_and_reset_fixes_it(spark, tmp_path):
    def run(transform):
        cfg = {"type": "streaming", "nodes": [_aggregating()]}
        manager, context = _manager(spark, tmp_path, {"p": cfg}, streaming_restart_max_attempts=3)
        manager.query_manager.transformation_registry.register("agg", transform)
        eid = manager.start_pipeline("p", cfg)
        assert manager.wait_for_pipeline_started(eid, 90)
        return manager, context, eid

    manager, context, eid = run(lambda df: df.selectExpr("value % 2 as k").groupBy("k").count())
    assert not manager.wait_for_pipeline_done(eid, 6)  # a few batches put state in the checkpoint
    manager.shutdown(20)

    changed = lambda df: df.selectExpr("value % 2 as k", "value % 3 as j").groupBy("k", "j").count()  # noqa: E731
    manager, context, eid = run(changed)
    try:
        assert manager.wait_for_pipeline_done(eid, 90)
        status = manager.get_pipeline_status(eid, True)
        reason = status["failed_nodes"]["n"]
        assert "not restarted" in reason and "ducta stream reset -p p --node n" in reason
        assert status["restarts"]["n"]["attempts"] == 0
    finally:
        manager.shutdown(20)

    assert apply_reset(reset_targets(context, "p", ["n"])).ok
    manager, context, eid = run(changed)
    try:
        assert not manager.wait_for_pipeline_done(eid, 8)  # it runs now
        assert not manager.get_pipeline_status(eid, True).get("failed_nodes")
    finally:
        manager.shutdown(20)


def test_a_reset_native_file_sink_reprocesses_instead_of_skipping(spark, tmp_path):
    source = tmp_path / "in"
    source.mkdir()
    node = {
        "name": "n",
        "input": {
            "format": "file_stream",
            "file_format": "json",
            "path": str(source),
            "schema": "id LONG",
        },
        "output": {"format": "parquet", "path": str(tmp_path / "sink")},
        "streaming": {"trigger": {"type": "available_now"}},
    }
    cfg = {"type": "streaming", "nodes": [node]}

    def run():
        manager, context = _manager(spark, tmp_path, {"p": cfg})
        eid = manager.start_pipeline("p", cfg)
        try:
            assert manager.wait_for_pipeline_done(eid, 120)
        finally:
            manager.shutdown(20)
        return context

    (source / "a.json").write_text("\n".join(json.dumps({"id": i}) for i in range(3)))
    context = run()
    (source / "b.json").write_text("\n".join(json.dumps({"id": i}) for i in range(3, 6)))
    result = apply_reset(reset_targets(context, "p"))
    assert result.ok and any(p.endswith("_spark_metadata") for p in result.removed)
    run()
    # Every source row once: the new log lists only the reprocessed batch.
    ids = sorted(r["id"] for r in spark.read.parquet(str(tmp_path / "sink")).collect())
    assert ids == list(range(6))
    assert Path(tmp_path / "sink" / "_spark_metadata").is_dir()


def test_a_kafka_sink_without_value_sends_each_row_as_json(spark):
    from ducta.stream.writers import kafka_payload

    df = spark.createDataFrame([("k1", 1, "a")], "key STRING, id INT, name STRING")
    out = kafka_payload(df)
    assert out.columns == ["key", "value"]
    row = out.collect()[0]
    assert row["key"] == "k1" and json.loads(row["value"]) == {"id": 1, "name": "a"}


def test_on_malformed_fail_raises_on_the_first_malformed_message(spark, tmp_path):
    from pyspark.sql import functions as F

    from ducta.stream.readers import KafkaStreamingReader

    df = spark.createDataFrame([('{"id": 1}',), ("broken",)], "value STRING").select(
        F.col("value").cast("binary").alias("value"),
        F.lit(None).cast("binary").alias("key"),
        F.current_timestamp().alias("timestamp"),
        F.lit("t").alias("topic"),
        F.lit(0).alias("partition"),
        F.lit(0).cast("long").alias("offset"),
    )
    parsed = KafkaStreamingReader._parse_json(
        df, KafkaStreamingReader(None)._ensure_schema("id INT"), "fail"
    )
    with pytest.raises(Exception, match="MALFORMED_RECORD|Malformed records"):
        parsed.collect()


def test_a_file_sink_logged_by_spark_is_refused_once_the_node_writes_batch_by_batch(
    spark, tmp_path
):
    """Pre-commit review 2026-12-10: the new files would be invisible to Spark readers."""
    (tmp_path / "sink" / "_spark_metadata").mkdir(parents=True)  # left by Spark's own sink
    node = {
        "name": "n",
        "input": {"format": "rate", "options": {"rowsPerSecond": 5}},
        "output": {"format": "parquet", "path": str(tmp_path / "sink")},
        "quarantine": {"reject_when": "value < 0"},
        "streaming": {"trigger": {"type": "processing_time", "interval": "1 second"}},
    }
    cfg = {"type": "streaming", "nodes": [node]}
    manager, _ = _manager(spark, tmp_path, {"p": cfg}, streaming_restart_max_attempts=2)
    eid = manager.start_pipeline("p", cfg)
    try:
        assert manager.wait_for_pipeline_done(eid, 90)
        reason = str(manager.get_pipeline_status(eid, True)["failed_nodes"]["n"])
        assert "_spark_metadata" in reason and "ducta stream reset -p p --node n" in reason
        assert not list((tmp_path / "sink").glob("*.parquet"))
    finally:
        manager.shutdown(20)


def test_a_message_field_named_like_a_kafka_column_wins(spark):
    """Pre-commit review 2026-12-10: a JSON `key` field made two `key` columns."""
    from pyspark.sql import functions as F

    from ducta.stream.readers import KafkaStreamingReader

    df = spark.createDataFrame([('{"key": "mine", "amount": 2.5}',)], "value STRING").select(
        F.col("value").cast("binary").alias("value"),
        F.lit("kafka-key").cast("binary").alias("key"),
        F.current_timestamp().alias("timestamp"),
        F.lit("t").alias("topic"),
        F.lit(0).alias("partition"),
        F.lit(0).cast("long").alias("offset"),
    )
    schema = KafkaStreamingReader(None)._ensure_schema("key STRING, amount DOUBLE")
    for policy in ("quarantine", "keep", "fail"):
        out = KafkaStreamingReader._parse_json(df, schema, policy)
        assert out.columns.count("key") == 1, policy
        assert out.collect()[0]["key"] == "mine"


def test_every_quarantined_row_of_a_node_has_the_malformed_column(spark, tmp_path):
    """Pre-commit review 2026-12-10: rejected rows lacked it, so one quarantine folder
    held files with different columns (a CSV one could not be read back)."""
    from ducta.stream.micro_batch import MicroBatchSink

    node = {
        "name": "n",
        "input": {
            "format": "kafka",
            "parse_json": True,
            "json_schema": "id INT",
            "options": {"kafka.bootstrap.servers": "b:9092", "subscribe": "t"},
        },
        "output": {"format": "csv", "path": str(tmp_path / "sink")},
        "quarantine": {"reject_when": "id < 0"},
    }
    context = {"global_config": {}, "output_path": str(tmp_path), "env": "dev", "spark": spark}
    sink = MicroBatchSink(
        context, node, "p", str(tmp_path / "ckpt"), query_id_reader=lambda s, c: "q"
    )
    rejected = sink._tag(spark.createDataFrame([(-1,)], "id INT"), "reject_when: id < 0", 0)
    assert "_ducta_malformed" in rejected.columns
    assert rejected.collect()[0]["_ducta_malformed"] is None


def test_a_lost_checkpoint_over_a_file_sink_is_refused_not_a_silent_loss(spark, tmp_path):
    """Review 2026-12-12: the run ended as a success and the new rows were never written."""
    import shutil

    source = tmp_path / "in"
    source.mkdir()
    node = {
        "name": "n",
        "input": {
            "format": "file_stream",
            "file_format": "json",
            "path": str(source),
            "schema": "id LONG",
        },
        "output": {"format": "parquet", "path": str(tmp_path / "sink")},
        "streaming": {"trigger": {"type": "available_now"}},
    }
    cfg = {"type": "streaming", "nodes": [node]}

    def run():
        manager, _ = _manager(spark, tmp_path, {"p": cfg}, streaming_restart_max_attempts=1)
        eid = manager.start_pipeline("p", cfg)
        try:
            assert manager.wait_for_pipeline_done(eid, 120)
            return manager.get_pipeline_status(eid, True).get("failed_nodes") or {}
        finally:
            manager.shutdown(20)

    (source / "a.json").write_text(json.dumps({"id": 1}))
    assert not run()
    shutil.rmtree(tmp_path / "dev" / "streaming_checkpoints")
    (source / "b.json").write_text(json.dumps({"id": 2}))
    assert "_spark_metadata" in str(run()["n"])
