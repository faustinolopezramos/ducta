"""Helpers shared by the tests that came from one module: test_streaming_exactly_once_live.py, test_streaming_quality_live.py."""

from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture
def context(spark, tmp_path):
    return SimpleNamespace(
        spark=spark,
        global_config={"output_path": str(tmp_path), "environment": "dev"},
        output_path=str(tmp_path),
        env="dev",
    )


def _rows(spark, n=20):
    return spark.createDataFrame(
        [(i, -1.0 if i % 4 == 0 else float(i), f"r{i % 2}") for i in range(n)],
        "id long, amount double, region string",
    )


def _node(tmp_path, fmt="parquet", **extra):
    node = {"name": "clean", "output": {"format": fmt, "path": str(tmp_path / "out")}}
    node.update(extra)
    return node
