"""drift_detection sees number columns and columns of few categories.

A status flipping from 90 % to 10 % ``paid`` and an amount tripling both came back
"inconclusive (0/2 had a usable baseline)": number columns had no distribution in
the baseline, and ``min_categories: 5`` skipped every column with fewer categories.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ducta.check import ValidationPhaseRunner
from ducta.check.baseline import build_baseline
from ducta.check.core import DFAdapter
from ducta.check.engine import execute_check

CONFIG = {"drift_detection": {"columns": ["status", "amount"]}}


def _frame(rng, paid=0.9, mean=100.0, rows=5000):
    other = (1 - paid) / 2
    return pd.DataFrame(
        {
            "status": rng.choice(["paid", "refunded", "cancelled"], rows, p=[paid, other, other]),
            "amount": rng.normal(mean, 10, rows),
        }
    )


def _drift(frame, baseline):
    return execute_check(
        "drift_detection", CONFIG["drift_detection"], frame, DFAdapter(frame), baseline=baseline
    )


@pytest.fixture
def rng():
    return np.random.default_rng(1)


def test_a_status_flip_and_a_tripled_amount_are_drift(rng):
    baseline = build_baseline(DFAdapter(_frame(rng)))
    result = _drift(_frame(rng, paid=0.1, mean=300), baseline)
    assert not result.passed
    assert result.details["status"]["drifted"]
    assert result.details["amount"]["method"] == "psi"
    assert result.details["amount"]["drifted"]


def test_the_same_distribution_is_not_drift(rng):
    baseline = build_baseline(DFAdapter(_frame(rng)))
    result = _drift(_frame(rng), baseline)
    assert result.passed, result.message
    assert result.details["amount"]["psi"] < 0.1


def test_only_the_amount_moving_names_only_the_amount(rng):
    baseline = build_baseline(DFAdapter(_frame(rng)))
    result = _drift(_frame(rng, mean=130), baseline)
    assert not result.passed
    assert "'amount'" in result.message and "'status'" not in result.message


def test_a_number_column_without_deciles_says_why(rng):
    legacy = {"amount": {"mean": 100.0, "std": 10.0}, "status": {"value_counts": {"paid": 1}}}
    frame = _frame(rng)
    result = execute_check(
        "drift_detection", {"columns": ["amount"]}, frame, DFAdapter(frame), baseline=legacy
    )
    assert not result.passed and result.is_warning
    assert "earlier version" in result.message


def test_a_single_category_today_says_why(rng):
    baseline = build_baseline(DFAdapter(_frame(rng)))
    frame = pd.DataFrame({"status": ["paid"] * 10})
    result = execute_check(
        "drift_detection", {"columns": ["status"]}, frame, DFAdapter(frame), baseline=baseline
    )
    assert not result.passed
    assert "min_categories is 2" in result.message


def test_end_to_end_through_the_runner(tmp_path, rng):
    runner = ValidationPhaseRunner(workspace_path=str(tmp_path))
    assert runner.run("orders", _frame(rng), {"checks": CONFIG}).passed
    report = runner.run("orders", _frame(rng, paid=0.1, mean=300), {"checks": CONFIG})
    (result,) = report.results
    assert not result.passed and result.is_warning


@pytest.mark.spark
def test_spark_and_pandas_agree(rng):
    pytest.importorskip("pyspark", minversion="3.5")
    from pyspark.sql import SparkSession

    spark = SparkSession.builder.master("local[1]").getOrCreate()
    before, after = _frame(rng), _frame(rng, paid=0.1, mean=300)
    spark_baseline = build_baseline(DFAdapter(spark.createDataFrame(before)))
    pandas_baseline = build_baseline(DFAdapter(before))
    assert spark_baseline["amount"]["quantiles"] == pytest.approx(
        pandas_baseline["amount"]["quantiles"], rel=0.05
    )
    for baseline, frame in (
        (spark_baseline, spark.createDataFrame(after)),
        (pandas_baseline, after),
    ):
        result = execute_check(
            "drift_detection", CONFIG["drift_detection"], frame, DFAdapter(frame), baseline=baseline
        )
        assert result.details["status"]["drifted"] and result.details["amount"]["drifted"]
