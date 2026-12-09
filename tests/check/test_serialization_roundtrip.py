"""What the quality output writes for a report and a gate (review 2026-12-09: 37% covered).

One row per check, with its details as JSON — values JSON has no type for (a
timestamp, a numpy number) are written as text instead of failing the write.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from ducta.check.core import CheckResult, CheckSeverity, QualityReport
from ducta.check.serialization import GateResultSerializer, QualityReportSerializer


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
    records = QualityReportSerializer.to_dict_records(_report(run_id="r1", workspace_path="/w"))
    assert [r["check_name"] for r in records] == ["range", "freshness"]
    first, second = records
    assert first["run_id"] == "r1" and first["workspace_path"] == "/w"
    assert first["severity"] == "ERROR" and second["severity"] == "WARNING"
    assert first["score"] == 0.5 and first["passed"] is False
    assert json.loads(first["details_json"]) == {"max": "100"}
    assert json.loads(second["details_json"])["latest"].startswith("2026-12-09")


def test_a_report_without_run_or_workspace_says_unknown():
    (record, _) = QualityReportSerializer.to_dict_records(_report())
    assert record["run_id"] == "unknown" and record["workspace_path"] == "unknown"


def test_a_context_without_spark_is_refused():
    with pytest.raises(ValueError, match="spark"):
        QualityReportSerializer.to_spark_dataframe(_report(), SimpleNamespace())
    with pytest.raises(ValueError, match="spark"):
        GateResultSerializer.to_spark_dataframe({}, SimpleNamespace())


def test_a_gate_result_uses_its_own_to_dict_else_its_attributes():
    class WithDict:
        def to_dict(self):
            return {"gate_name": "g", "action": "block"}

    assert GateResultSerializer.to_dict(WithDict()) == {"gate_name": "g", "action": "block"}

    plain = SimpleNamespace(gate_name="g", action="warn", triggered_rules=["max_errors"], score=0.4)
    out = GateResultSerializer.to_dict(plain)
    assert out["action"] == "warn" and out["triggered_rules"] == ["max_errors"]
    assert out["score"] == 0.4 and "timestamp" in out


def test_spark_frames_for_a_report_an_empty_report_and_a_gate():
    pytest.importorskip("pyspark")
    from pyspark.sql import SparkSession

    context = SimpleNamespace(spark=SparkSession.builder.master("local[1]").getOrCreate())
    sdf = QualityReportSerializer.to_spark_dataframe(_report(run_id="r1"), context)
    assert sdf.count() == 2 and "details_json" in sdf.columns

    empty = QualityReportSerializer.to_spark_dataframe(
        QualityReport(dataset_name="d", passed=True), context
    )
    assert empty.count() == 0 and empty.columns == [
        "run_id",
        "dataset_name",
        "check_name",
        "passed",
    ]

    gate = SimpleNamespace(gate_name="g", action="block", triggered_rules=["max_errors"], score=0.1)
    row = GateResultSerializer.to_spark_dataframe(gate, context).first()
    assert json.loads(row["triggered_rules"]) == ["max_errors"]
