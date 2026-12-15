"""accepted_values: every value of a column is one of a fixed set."""

from __future__ import annotations

import pandas as pd
import pytest

from ducta.check.core import DFAdapter
from ducta.check.engine import execute_check

STATUS = ["paid", "refunded", None, "PAID", "paid"]


def _run(frame, **config):
    config = {"column": "status", "values": ["paid", "refunded"], **config}
    return execute_check("accepted_values", config, frame, DFAdapter(frame))


@pytest.fixture(params=["pandas", "spark"])
def frame(request):
    data = pd.DataFrame({"status": STATUS})
    if request.param == "pandas":
        return data
    pytest.importorskip("pyspark", minversion="3.5")
    from pyspark.sql import SparkSession

    spark = SparkSession.builder.master("local[1]").getOrCreate()
    return spark.createDataFrame([(s,) for s in STATUS], "status STRING")


def test_a_value_outside_the_set_fails_and_is_quoted(frame):
    result = _run(frame)
    assert not result.passed
    assert result.details["violations"] == 1
    assert result.details["examples"] == ["PAID"]
    assert "'PAID'" in result.message


def test_nulls_are_not_violations_unless_asked(frame):
    assert _run(frame, values=["paid", "refunded", "PAID"]).passed
    result = _run(frame, values=["paid", "refunded", "PAID"], ignore_nulls=False)
    assert not result.passed and result.details["violations"] == 1


def test_max_rate_tolerates_a_share(frame):
    assert _run(frame, max_rate=0.2).passed
    assert not _run(frame, max_rate=0.1).passed


def test_values_are_required():
    data = pd.DataFrame({"status": STATUS})
    assert "non-empty list" in _run(data, values=[]).message


def test_a_missing_column_says_so():
    data = pd.DataFrame({"other": [1]})
    assert not _run(data).passed


def test_preflight_knows_its_parameters():
    from ducta.check.params import CHECK_PARAMS

    assert set(CHECK_PARAMS["accepted_values"]) == {"column", "values", "max_rate", "ignore_nulls"}
