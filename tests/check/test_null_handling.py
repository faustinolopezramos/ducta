"""Missing values and null counts.

Regressions for the 2026-11-12 review of ducta.check: one test per finding.

Each test failed on the code before the fix (see the review's reproduction scripts).
"""

import pandas as pd
import pytest

from ducta.check import ValidationPhaseRunner
from ducta.check.checks.structural import NullRateCheck, RangeCheck
from ducta.check.core import DFAdapter
from tests.check.engine_support import _config


class TestMissingValues:
    def test_pandas_mean_of_an_all_null_column_is_none(self):
        adapter = DFAdapter(pd.DataFrame({"a": [None, None]}, dtype=float))
        assert adapter.mean_std("a") == (None, None)
        assert adapter.percentile("a", 50) is None

    def test_anomaly_detection_does_not_pass_a_column_gone_null(self, tmp_path):
        cfg = {"checks": {"anomaly_detection": {"columns": ["amount"]}}}
        runner = ValidationPhaseRunner(workspace_path=str(tmp_path))
        runner.run("t", pd.DataFrame({"amount": [10.0, 12.0, 11.0]}), cfg)
        report = runner.run("t", pd.DataFrame({"amount": [None] * 3}, dtype=float), cfg)
        (result,) = report.results
        assert not result.passed
        assert result.details["amount"] == {"skipped": "no non-null values"}

    def test_spark_range_sees_a_value_next_to_a_nan(self):
        pytest.importorskip("pyspark", minversion="3.5")
        from pyspark.sql import SparkSession

        spark = SparkSession.builder.master("local[1]").getOrCreate()
        sdf = spark.createDataFrame([(1.0,), (1e9,), (float("nan"),)], ["amount"])
        result = RangeCheck().run(
            sdf, _config(column="amount", min=0, max=100), DFAdapter(sdf), None
        )
        assert not result.passed
        assert result.details["actual_max"] == 1e9
        assert DFAdapter(sdf).null_counts(["amount"]) == {"amount": 1}


def test_null_counts_matches_null_count_on_pandas():
    df = pd.DataFrame({"a": [1, None, 3], "b": [None, None, "x"]})
    adapter = DFAdapter(df)
    assert adapter.null_counts(["a", "b"]) == {"a": 1, "b": 2}
    result = NullRateCheck().run(df, _config(threshold=0.4), adapter, None)
    assert not result.passed
    assert set(result.details) == {"b"}
