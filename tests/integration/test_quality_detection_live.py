"""What the quality checks now catch, and how often they read the data, on Spark.

Each test was a probe of the check review of 2026-12-09, failing before the change:
a mean 62 % up passed anomaly_detection; a status flip and a tripled amount were
"inconclusive" for drift_detection; a validation of 7 checks was 20+ Spark jobs,
each re-reading the frame. The history here is a parquet table with entries written
before ``metrics`` existed, as an upgraded project has.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ducta.check import ValidationPhaseRunner
from ducta.check.core import QualityChecksFailed

pytestmark = pytest.mark.spark


def _runner(spark, tmp_path):
    context = SimpleNamespace(
        spark=spark,
        output_path=str(tmp_path),
        global_config={
            "output_path": str(tmp_path),
            "environment": "dev",
            "quality": {"output": {"format": "parquet"}},
        },
    )
    return ValidationPhaseRunner(context=context)


def _orders(spark, seed, scale=1.0, paid=0.9, rows=20_000):
    from pyspark.sql import functions as F

    other = (1 - paid) / 2
    status = (
        F.when(F.rand(seed) < paid, "paid")
        .when(F.rand(seed + 1) < 0.5, "refunded")
        .otherwise("cancelled")
    )
    if other == 0:
        status = F.lit("paid")
    return (
        spark.range(rows)
        .withColumn("amount", F.rand(seed + 2) * 1000 * scale)
        .withColumn("status", status)
    )


def test_anomaly_and_drift_are_caught_on_a_parquet_history(spark, tmp_path):
    runner = _runner(spark, tmp_path)
    # An entry from before metrics/failed_checks existed: the table must still read.
    runner.storage.save_history(
        [
            {
                "row_count": 20_000,
                "timestamp": "2026-01-01T00:00:00+00:00",
                "score": 1.0,
                "errors_count": 0,
                "warnings_count": 0,
                "gate_action": "none",
            }
        ],
        "orders",
    )
    checks = {
        "checks": {
            "anomaly_detection": {"columns": ["amount"]},
            "drift_detection": {"columns": ["status", "amount"]},
        }
    }
    report = runner.run("orders", _orders(spark, 1), checks)
    assert report.passed

    with pytest.raises(QualityChecksFailed) as failure:
        runner.run("orders", _orders(spark, 2, scale=1.62, paid=0.1), checks)
    results = {r.check_name: r for r in failure.value.results}
    assert not results["anomaly_detection"].passed
    assert not results["drift_detection"].passed  # at WARNING

    history = runner.storage.load_history("orders")
    assert history[0]["metrics"] == {}
    assert history[1]["metrics"]["amount"]["mean"] == pytest.approx(500, rel=0.05)
    # ERROR failures only: drift is a warning, and warnings keep a run in the series.
    assert history[-1]["failed_checks"] == ["anomaly_detection"]


def test_drift_is_named_per_column(spark, tmp_path):
    runner = _runner(spark, tmp_path)
    checks = {"checks": {"drift_detection": {"columns": ["status", "amount"]}}}
    runner.run("orders", _orders(spark, 1), checks)
    report = runner.run("orders", _orders(spark, 2, scale=3.0, paid=0.1), checks)
    (result,) = report.results
    assert not result.passed
    assert result.details["status"]["drifted"] and result.details["amount"]["drifted"]


def test_seven_checks_read_the_frame_a_handful_of_times(spark, tmp_path):
    from pyspark.sql import functions as F

    source = str(tmp_path / "src")
    _orders(spark, 1).write.parquet(source)
    checks = {
        "checks": {
            "empty_dataset": True,
            "row_count": {"min": 1},
            "null_rate": {"columns": ["amount", "status"], "threshold": 0.1},
            "range": {"column": "amount", "min": 0},
            "duplicates": {"columns": ["id"]},
            "anomaly_detection": {"columns": ["amount"]},
            "incremental_volume": {},
        }
    }
    runner = _runner(spark, tmp_path / "q")
    sc = spark.sparkContext
    jobs = []
    for run in range(3):
        frame = spark.read.parquet(source).withColumn("x", F.col("amount") * 1)
        sc.setJobGroup(f"quality-{run}", "validation")
        assert runner.run("orders", frame, checks).passed
        jobs.append(len(sc.statusTracker().getJobIdsForGroup(f"quality-{run}")))
        assert not frame.is_cached  # held for the checks, released after
    # The first run also writes the baseline; later runs were 20+ jobs.
    assert jobs[-1] <= 12, jobs
