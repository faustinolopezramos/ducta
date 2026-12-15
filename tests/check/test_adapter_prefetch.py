"""DFAdapter measures once: the prefetch gives the numbers the checks measured one by one.

A validation of 7 checks was 20+ Spark jobs, each re-reading the frame. The cache must
not change a single verdict: these tests hold the prefetched figures to the ones a
fresh adapter measures, with nulls and NaN in the data.
"""

from __future__ import annotations

import math

import pandas as pd
import pytest

from ducta.check.core import DFAdapter
from ducta.check.engine import execute_check
from ducta.check.measure import measured_once, metric_needs

ROWS = [
    (1, 10.0, "a", 5),
    (2, float("nan"), "b", None),
    (3, None, None, 7),
    (4, 40.0, "a", 9),
]


@pytest.fixture(scope="module")
def spark():
    pytest.importorskip("pyspark", minversion="3.5")
    from pyspark.sql import SparkSession

    return SparkSession.builder.master("local[1]").getOrCreate()


@pytest.fixture
def sdf(spark):
    return spark.createDataFrame(ROWS, "id INT, amount DOUBLE, cat STRING, qty INT")


def _same(left, right):
    if left is None or right is None:
        return left is right
    return math.isclose(float(left), float(right), rel_tol=1e-9)


@pytest.mark.spark
def test_prefetched_figures_equal_the_ones_measured_one_by_one(sdf):
    cached = DFAdapter(sdf)
    cached.prefetch(["amount", "cat", "qty"], ["amount", "qty"], ["amount", "qty"])
    fresh = DFAdapter(sdf)

    assert cached.count() == fresh.count() == 4
    assert cached.null_counts(["amount", "cat", "qty"]) == fresh.null_counts(
        ["amount", "cat", "qty"]
    )
    for column in ("amount", "qty"):
        assert all(map(_same, cached.min_max(column), fresh.min_max(column)))
        assert all(map(_same, cached.mean_std(column), fresh.mean_std(column)))
    # NaN is missing, never the maximum or part of the mean.
    assert cached.null_count("amount") == 2
    assert cached.min_max("amount") == (10.0, 40.0)


@pytest.mark.spark
def test_one_job_answers_what_the_checks_ask(sdf, spark):
    adapter = DFAdapter(sdf)
    entries = [
        ("null_rate", {"columns": ["amount", "cat"]}),
        ("range", {"column": "qty", "min": 0}),
        ("anomaly_detection", {"columns": ["amount"]}),
    ]
    sc = spark.sparkContext
    sc.setJobGroup("one-aggregation", "reference")
    sdf.selectExpr("count(1)").collect()
    one_aggregation = len(sc.statusTracker().getJobIdsForGroup("one-aggregation"))
    sc.setJobGroup("prefetch-test", "one aggregation")
    adapter.prefetch(*metric_needs(entries, adapter))
    assert len(sc.statusTracker().getJobIdsForGroup("prefetch-test")) == one_aggregation

    sc.setJobGroup("after-prefetch", "no job")
    adapter.count()
    adapter.null_counts(["amount", "cat"])
    adapter.min_max("qty")
    adapter.mean_std("amount")
    assert sc.statusTracker().getJobIdsForGroup("after-prefetch") == []


@pytest.mark.spark
def test_a_column_of_the_wrong_type_is_left_to_its_check(sdf):
    adapter = DFAdapter(sdf)
    adapter.prefetch(minmax_columns=["cat", "missing"], moment_columns=["cat"])
    assert "cat" not in adapter._extremes and "missing" not in adapter._extremes
    assert "cat" not in adapter._moments


@pytest.mark.spark
def test_an_uncached_frame_is_held_for_its_checks_and_released_after(sdf):
    adapter = DFAdapter(sdf)
    entries = [("row_count", {"min": 1}), ("null_rate", {"columns": ["id"]})]
    with measured_once(sdf, adapter, entries):
        assert sdf.is_cached
    assert not sdf.is_cached


@pytest.mark.spark
def test_a_frame_marked_no_cache_is_not_cached(sdf):
    """A stream micro-batch Spark cannot cache: caching it would fail every check."""
    from ducta.check.measure import NO_CACHE_ATTR

    setattr(sdf, NO_CACHE_ATTR, True)
    try:
        adapter = DFAdapter(sdf)
        entries = [("row_count", {"min": 1}), ("null_rate", {"columns": ["id"]})]
        with measured_once(sdf, adapter, entries):
            assert not sdf.is_cached
    finally:
        delattr(sdf, NO_CACHE_ATTR)


@pytest.mark.spark
def test_a_cached_frame_stays_cached(sdf, spark):
    """The pipeline caches a node's output before its checks: they must not drop it.

    ``duplicates`` used to cache() and unpersist() the frame it was given, which took
    the node's own cache away; every later check and the write re-ran the node.
    """
    sdf.cache()
    try:
        adapter = DFAdapter(sdf)
        entries = [("duplicates", {"columns": ["id"]}), ("row_count", {"min": 1})]
        with measured_once(sdf, adapter, entries):
            for name, config in entries:
                assert execute_check(name, config, sdf, adapter).passed
        assert sdf.is_cached
    finally:
        sdf.unpersist()


def test_pandas_counts_once():
    frame = pd.DataFrame({"a": [1, 2, None]})
    adapter = DFAdapter(frame)
    adapter.prefetch(["a"], ["a"], ["a"])
    assert adapter.count() == 3
    frame.drop(index=0, inplace=True)  # the adapter's frame never changes in a run
    assert adapter.count() == 3
    assert adapter.null_count("a") == 1


def test_verdicts_are_the_same_with_and_without_the_prefetch():
    frame = pd.DataFrame({"id": [1, 2, 3, 3], "amount": [1.0, None, 3.0, 4.0]})
    entries = [
        ("row_count", {"min": 1}),
        ("null_rate", {"columns": ["amount"], "threshold": 0.1}),
        ("range", {"column": "amount", "min": 0, "max": 3.5}),
        ("duplicates", {"columns": ["id"]}),
    ]
    plain = DFAdapter(frame)
    prefetched = DFAdapter(frame)
    prefetched.prefetch(*metric_needs(entries, prefetched))
    for name, config in entries:
        assert (
            execute_check(name, config, frame, plain).passed
            == execute_check(name, config, frame, prefetched).passed
        )
