"""check review 2026-12-09.

- ``range`` on numbers stored as text compared them as text on pandas: ``"100"`` sat
  below ``"7"``, and a 100 passed ``max: 50``. Spark raised instead.
- A column that is missing gave a raw ``KeyError`` message in range/duplicates.
- ``range`` on an all-null column said "values within range" having compared nothing.
"""

from __future__ import annotations

import pandas as pd
import pytest

from ducta.check.checks.model import PredictionContractCheck
from ducta.check.checks.structural import DuplicateCheck, RangeCheck
from ducta.check.core import DFAdapter, NonNumericColumn


def _config(**params):
    return type("CheckConfig", (), params)()


def _range(df, **params):
    return RangeCheck().run(df, _config(column="amount", **params), DFAdapter(df), None)


def _spark():
    pytest.importorskip("pyspark")
    from pyspark.sql import SparkSession

    return SparkSession.builder.master("local[1]").getOrCreate()


# ── numbers stored as text ───────────────────────────────────────────────────


def test_pandas_range_compares_numeric_text_as_numbers():
    result = _range(pd.DataFrame({"amount": ["5", "100", "7", None]}), max=50)
    assert not result.passed
    assert result.details["actual_min"] == 5.0 and result.details["actual_max"] == 100.0


def test_spark_range_compares_numeric_text_as_numbers():
    sdf = _spark().createDataFrame([("5",), ("100",), ("7",), (None,)], "amount string")
    result = RangeCheck().run(sdf, _config(column="amount", max=50), DFAdapter(sdf), None)
    assert not result.passed
    assert result.details["actual_max"] == 100.0


def test_text_that_is_not_a_number_fails_with_the_same_message_on_both_engines():
    pdf = pd.DataFrame({"amount": ["5", "abc", None]})
    sdf = _spark().createDataFrame([("5",), ("abc",), (None,)], "amount string")
    messages = [
        RangeCheck().run(df, _config(column="amount", max=50), DFAdapter(df), None)
        for df in (pdf, sdf)
    ]
    assert not any(r.passed for r in messages)
    expected = "Column 'amount' is not numeric: 1 value(s) are not numbers (like 'abc')"
    assert [r.message for r in messages] == [expected, expected]


def test_a_date_column_is_not_numeric():
    df = pd.DataFrame({"amount": pd.date_range("2026-01-01", periods=3)})
    with pytest.raises(NonNumericColumn, match="type datetime64"):
        DFAdapter(df).numeric_min_max("amount")


def test_a_numeric_column_is_unchanged():
    result = _range(pd.DataFrame({"amount": [1, 20, 3]}), min=0, max=50)
    assert result.passed
    assert result.details == {"actual_min": 1.0, "actual_max": 20.0}


def test_prediction_contract_measures_numeric_text_as_numbers():
    df = pd.DataFrame({"score": ["0.2", "1.5"]})
    result = PredictionContractCheck().run(
        df, _config(column="score", min=0, max=1), DFAdapter(df), None
    )
    assert not result.passed and "maximum 1.5 is above 1" in result.message


def test_prediction_contract_on_text_fails_clearly():
    df = pd.DataFrame({"score": ["0.2", "high"]})
    result = PredictionContractCheck().run(
        df, _config(column="score", min=0, max=1), DFAdapter(df), None
    )
    assert not result.passed and "is not numeric" in result.message


# ── missing column, all-null column ──────────────────────────────────────────


def test_range_on_a_missing_column_names_it():
    result = _range(pd.DataFrame({"x": [1]}), max=5)
    assert not result.passed
    assert result.message == "Column(s) not found in dataset: amount"


def test_duplicates_on_a_missing_column_names_it():
    df = pd.DataFrame({"x": [1, 1]})
    result = DuplicateCheck().run(df, _config(columns=["id"]), DFAdapter(df), None)
    assert not result.passed
    assert result.message == "Column(s) not found in dataset: id"


def test_range_on_an_all_null_column_says_there_was_nothing_to_check():
    result = _range(pd.DataFrame({"amount": [None, None]}, dtype=float), max=5)
    assert result.passed
    assert result.message == "Column 'amount' has no non-null values: nothing to check"
