"""Stratified splits refuse rows without a label, on pandas and Spark."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from ducta.mlrun.gc import ModelGarbageCollector, pinned_versions
from ducta.mlrun.model_registry import ModelRegistry
from ducta.mlrun.split import SplitError, kfold_splits, split_dataframe
from ducta.mlrun.storage import LocalStorageBackend
from ducta.setting.project.loader import ProjectConfigError, validate_project


def _labeled():
    return pd.DataFrame(
        {"x": range(10), "label": ["a", "b", None, "a", "b", "a", "b", None, "a", "b"]}
    )


def test_stratified_refuses_rows_without_a_label():
    with pytest.raises(SplitError, match=r"2 row\(s\) have no 'label'"):
        split_dataframe(
            _labeled(), {"method": "stratified", "stratify_col": "label", "test_size": 0.3}
        )


def test_stratified_kfold_refuses_rows_without_a_label():
    with pytest.raises(SplitError, match="have no 'label'"):
        kfold_splits(_labeled(), {"method": "stratified", "stratify_col": "label"}, n_splits=2)


@pytest.mark.parametrize("label", ["string", "double"])
def test_stratified_refuses_rows_without_a_label_on_spark(label):
    pytest.importorskip("pyspark", minversion="3.5")
    from pyspark.sql import SparkSession

    spark = SparkSession.builder.master("local[1]").getOrCreate()
    rows = [(i, None if i in (2, 7) else ("a" if i % 2 else "b")) for i in range(10)]
    if label == "double":
        rows = [
            (i, float("nan") if i == 2 else (None if i == 7 else float(i % 2))) for i in range(10)
        ]
    sdf = spark.createDataFrame(rows, f"x int, label {label}")
    with pytest.raises(SplitError, match=r"2 row\(s\) have no 'label'"):
        split_dataframe(sdf, {"method": "stratified", "stratify_col": "label", "test_size": 0.3})
