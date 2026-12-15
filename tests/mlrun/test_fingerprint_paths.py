"""Every path of the data fingerprint (review 2026-12-09: 43% covered, Spark untested).

What a certificate relies on: the same rows give the same fingerprint in any order
and with the columns reordered; any changed value, swapped column name or extra row
gives another; ``auto`` says what it chose; two fingerprints are compared only when
they were made the same way.
"""

from __future__ import annotations

import pandas as pd
import pytest

from ducta.mlrun.fingerprint import (
    ALGO_DELTA_VERSION,
    ALGO_SCHEMA_ONLY,
    ALGO_SPARK_EXACT,
    ALGO_SPARK_EXACT_CRYPTO,
    ALGO_SPARK_SAMPLE,
    DataFingerprint,
    comparable,
    normalize_mode,
)


@pytest.fixture(scope="module")
def spark():
    pytest.importorskip("pyspark", minversion="3.5")
    from pyspark.sql import SparkSession

    return SparkSession.builder.master("local[1]").getOrCreate()


_ROWS = [(1, "a", 1.5), (2, "b", None), (3, None, 3.0)]
_SCHEMA = "id int, name string, amount double"


def _fp(df, mode, **kwargs):
    return DataFingerprint.from_file_and_df("ds", "/nonexistent", df, mode=mode, **kwargs)


@pytest.mark.parametrize(
    "mode, algorithm",
    [("exact", ALGO_SPARK_EXACT), ("exact_crypto", ALGO_SPARK_EXACT_CRYPTO)],
)
def test_spark_full_scan_ignores_row_and_column_order(spark, mode, algorithm):
    base = _fp(spark.createDataFrame(_ROWS, _SCHEMA), mode)
    shuffled = spark.createDataFrame(list(reversed(_ROWS)), _SCHEMA).select("amount", "id", "name")
    again = _fp(shuffled, mode)
    assert base.algorithm == algorithm and base.row_count == 3 and base.engine == "spark"
    assert base.fingerprint == again.fingerprint


@pytest.mark.parametrize("mode", ["exact", "exact_crypto"])
def test_spark_full_scan_sees_a_changed_value_and_an_extra_row(spark, mode):
    base = _fp(spark.createDataFrame(_ROWS, _SCHEMA), mode)
    changed = _fp(
        spark.createDataFrame([(1, "a", 1.5), (2, "b", 0.0), (3, None, 3.0)], _SCHEMA), mode
    )
    extra = _fp(spark.createDataFrame(_ROWS + [(4, "d", 4.0)], _SCHEMA), mode)
    assert len({base.fingerprint, changed.fingerprint, extra.fingerprint}) == 3


def test_spark_exact_sees_two_swapped_column_names(spark):
    a = _fp(spark.createDataFrame([(1, 2)], "x int, y int"), "exact")
    b = _fp(spark.createDataFrame([(1, 2)], "y int, x int"), "exact")
    assert a.schema_hash == b.schema_hash  # same names, same types
    assert a.fingerprint != b.fingerprint  # but x=1 is not y=1


def test_spark_sample_and_schema_modes(spark):
    df = spark.createDataFrame(_ROWS, _SCHEMA)
    sample = _fp(df, "sample", sample_rows=2)
    assert sample.algorithm == ALGO_SPARK_SAMPLE
    assert sample.details["sample_rows_covered"] == 2
    assert sample.fingerprint == _fp(df, "sample", sample_rows=2).fingerprint

    schema = _fp(df, "schema")
    assert schema.algorithm == ALGO_SCHEMA_ONLY and schema.row_count == 3


@pytest.mark.parametrize("mode", ["exact", "sample"])
def test_spark_without_columns_is_schema_only_and_says_why(spark, mode):
    fp = _fp(spark.range(3).select(), mode)
    assert fp.algorithm == ALGO_SCHEMA_ONLY
    assert fp.degraded_reason == "dataframe has no columns"


def test_pandas_exact_ignores_row_order_and_index():
    df = pd.DataFrame({"id": [1, 2, 3], "name": ["a", "b", None]})
    shuffled = df.iloc[[2, 0, 1]][["name", "id"]]
    assert _fp(df, "exact").fingerprint == _fp(shuffled, "exact").fingerprint
    changed = df.assign(name=["a", "b", "c"])
    assert _fp(df, "exact").fingerprint != _fp(changed, "exact").fingerprint


def test_pandas_sample_takes_head_middle_and_tail():
    df = pd.DataFrame({"id": range(100)})
    fp = _fp(df, "sample", sample_rows=9)
    assert fp.details == {"sample_rows_covered": 9, "sampling": "head+middle+tail"}
    # 3 rows each: head 0–2, tail 97–99, and every 31st of the middle (3, 34, 65).
    sampled, unsampled = df.copy(), df.copy()
    sampled.loc[34, "id"] = -1
    unsampled.loc[50, "id"] = -1
    assert _fp(sampled, "sample", sample_rows=9).fingerprint != fp.fingerprint
    assert _fp(unsampled, "sample", sample_rows=9).fingerprint == fp.fingerprint


def test_auto_explains_what_it_chose(tmp_path):
    df = pd.DataFrame({"id": [1, 2]})
    path = tmp_path / "a.csv"
    df.to_csv(path, index=False)

    small = DataFingerprint.from_file_and_df("ds", str(path), df, mode="auto")
    assert small.mode == "exact" and "every row" in small.details["auto_selected"]

    big = DataFingerprint.from_file_and_df("ds", str(path), df, mode="auto", exact_max_bytes=1)
    assert big.mode == "sample" and "sampled" in big.details["auto_selected"]

    window = {"column": "ts", "start": "a", "end": "b"}
    windowed = DataFingerprint.from_file_and_df(
        "ds", str(path), df, mode="auto", window=window, exact_max_bytes=1
    )
    assert windowed.mode == "exact" and windowed.details["window"] == window

    unknown = _fp(df, "auto")
    assert "size unknown" in unknown.details["auto_selected"]


def test_auto_names_a_delta_table_by_its_version():
    df = pd.DataFrame({"id": [1]})
    v3 = _fp(df, "auto", delta={"table_id": "main.sales", "version": 3})
    v4 = _fp(df, "auto", delta={"table_id": "main.sales", "version": 4})
    assert v3.algorithm == ALGO_DELTA_VERSION and v3.engine == "delta"
    assert v3.details["delta_version"] == 3
    assert v3.fingerprint != v4.fingerprint


def test_an_unknown_mode_falls_back_to_exact():
    assert normalize_mode("fastest") == "exact"
    assert normalize_mode(None) == "exact"
    assert normalize_mode(" Sample ") == "sample"


def test_an_unsupported_frame_is_schema_only_and_says_why():
    fp = _fp([1, 2, 3], "exact")
    assert fp.algorithm == ALGO_SCHEMA_ONLY
    assert fp.degraded_reason == "unsupported dataframe type list"


def test_comparable_only_for_the_same_algorithm_and_engine():
    a = {"algorithm": ALGO_SPARK_EXACT, "engine": "spark"}
    assert comparable(a, dict(a)) == (True, None)
    assert comparable(a, {})[1] == "no fingerprint algorithm recorded"
    assert "algorithm differs" in comparable(a, {**a, "algorithm": ALGO_SPARK_SAMPLE})[1]
    assert "engine differs" in comparable(a, {**a, "engine": "pandas"})[1]
    schema = {"algorithm": ALGO_SCHEMA_ONLY, "engine": "spark"}
    assert (
        comparable(schema, dict(schema))[1] == "schema-only fingerprints carry no content evidence"
    )


def test_a_directory_dataset_is_sized_by_its_files(tmp_path):
    (tmp_path / "part-0").write_bytes(b"x" * 10)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "part-1").write_bytes(b"y" * 5)
    fp = DataFingerprint.from_file_and_df(
        "ds", str(tmp_path), pd.DataFrame({"a": [1]}), mode="exact"
    )
    assert fp.file_size_bytes == 15
    assert fp.raw_file_hash is None  # no single file to hash
