"""ducta.pandas_to_spark: missing text values reach Spark as null on any pandas version."""

from __future__ import annotations

import pandas as pd

from ducta.pandas_to_spark import spark_ready


def test_a_missing_text_value_becomes_none():
    frame = pd.DataFrame({"s": ["x", None], "o": pd.Series(["y", float("nan")], dtype=object)})

    ready = spark_ready(frame)

    assert ready["s"].tolist() == ["x", None]
    assert ready["o"].tolist() == ["y", None]


def test_the_callers_frame_is_not_changed():
    frame = pd.DataFrame({"s": ["x", None]})
    before = frame.dtypes.to_dict()

    spark_ready(frame)

    assert frame.dtypes.to_dict() == before
    assert frame["s"].isna().tolist() == [False, True]


def test_a_frame_with_nothing_missing_is_returned_as_is():
    frame = pd.DataFrame({"s": ["x", "y"], "n": [1.0, None]})

    assert spark_ready(frame) is frame


def test_numbers_and_duplicate_column_names_are_left_alone():
    frame = pd.DataFrame([["x", None, 1.0], [None, "z", None]], columns=["a", "a", "n"])

    ready = spark_ready(frame)

    assert ready.iloc[:, 0].tolist() == ["x", None]
    assert ready.iloc[:, 1].tolist() == [None, "z"]
    assert ready["n"].dtype == "float64" and ready["n"].isna().tolist() == [False, True]
