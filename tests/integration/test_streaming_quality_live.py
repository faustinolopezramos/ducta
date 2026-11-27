"""Stream quality on a real Spark session: config errors write nothing, the baseline is kept.

Regressions for the 2026-11-12 review of ducta.stream, on a real Spark session.

Each test failed on the code before the fix (see the review's reproduction scripts).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ducta.stream.micro_batch import MicroBatchSink
from tests.integration.stream_sink_support import (
    _node,
    _rows,
    context,  # noqa: F401 — pytest fixtures, used by name
)

pytestmark = pytest.mark.spark


def test_quality_that_cannot_run_writes_nothing(context, spark, tmp_path):
    from ducta.check.core import QualityConfigError

    node = _node(
        tmp_path, data_quality={"checks": {"null_rate": {"columns": ["id"], "severity": "warnig"}}}
    )
    with pytest.raises(QualityConfigError):
        MicroBatchSink(context, node, "p", "/nowhere")(_rows(spark), 0)
    assert not (tmp_path / "out").exists()


def test_the_baseline_is_saved_from_the_first_batch_with_rows(context, spark, tmp_path):
    # The baseline is built with toPandas(): Arrow, if an earlier test turned it on in
    # this shared session, cannot run on JDK 21 with Spark 3.5 (a known local limit).
    arrow = "spark.sql.execution.arrow.pyspark.enabled"
    previous = spark.conf.get(arrow, "false")
    spark.conf.set(arrow, "false")
    try:
        _baseline_is_saved(context, spark, tmp_path)
    finally:
        spark.conf.set(arrow, previous)


def _baseline_is_saved(context, spark, tmp_path):
    node = _node(tmp_path, data_quality={"checks": {"anomaly_detection": {"columns": ["amount"]}}})
    sink = MicroBatchSink(context, node, "p", "/nowhere")
    sink(_rows(spark).limit(0), 0)
    sink(_rows(spark), 1)
    assert list(Path(context.output_path).rglob("baseline.json"))
    history = list(Path(context.output_path).rglob("history.json"))
    assert history, "a local JSON history is written every batch"
