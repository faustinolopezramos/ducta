"""What the quality export writes for a report: one row per check.

Its details are JSON text — values JSON has no type for (a timestamp, a numpy
number) are written as text instead of failing the write.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from ducta.check.core import CheckResult, CheckSeverity, QualityReport
from ducta.check.output_manager import _report_frame, report_records


def _report(**kwargs) -> QualityReport:
    return QualityReport(
        dataset_name="orders",
        passed=False,
        results=[
            CheckResult("range", False, CheckSeverity.ERROR, "too high", {"max": np.int64(100)}),
            CheckResult(
                "freshness",
                True,
                CheckSeverity.WARNING,
                "fresh",
                {"latest": datetime(2026, 12, 9, tzinfo=timezone.utc), "nan": float("nan")},
            ),
        ],
        score=0.5,
        **kwargs,
    )


def test_one_record_per_check_with_its_details_as_json():
    records = report_records(_report(run_id="r1", workspace_path="/w"))
    assert [r["check_name"] for r in records] == ["range", "freshness"]
    first, second = records
    assert first["run_id"] == "r1" and first["workspace_path"] == "/w"
    assert first["severity"] == "ERROR" and second["severity"] == "WARNING"
    assert first["score"] == 0.5 and first["passed"] is False
    assert json.loads(first["details_json"]) == {"max": "100"}
    assert json.loads(second["details_json"])["latest"].startswith("2026-12-09")


def test_a_report_without_run_or_workspace_says_unknown():
    (record, _) = report_records(_report())
    assert record["run_id"] == "unknown" and record["workspace_path"] == "unknown"


def test_a_context_without_spark_is_refused():
    with pytest.raises(ValueError, match="spark"):
        _report_frame(_report(), SimpleNamespace())


def test_spark_frames_for_a_report_and_an_empty_report():
    pytest.importorskip("pyspark", minversion="3.5")
    from pyspark.sql import SparkSession

    context = SimpleNamespace(spark=SparkSession.builder.master("local[1]").getOrCreate())
    sdf = _report_frame(_report(run_id="r1"), context)
    assert sdf.count() == 2 and "details_json" in sdf.columns

    empty = _report_frame(QualityReport(dataset_name="d", passed=True), context)
    assert empty.count() == 0 and empty.columns == [
        "run_id",
        "dataset_name",
        "check_name",
        "passed",
    ]
