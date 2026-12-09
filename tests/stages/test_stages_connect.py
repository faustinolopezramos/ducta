"""Declarative stages on Spark Connect, the session Databricks Connect gives.

Connect resolves a temp view by name when the result runs, not when ``session.sql`` is
called, so a view dropped in between is gone. Classic Spark does not show this.

It runs in a child process: one Python process cannot hold a classic and a Connect
session. Skipped without Spark 4 and the Connect packages (``pyspark[connect]``);
``DUCTA_REQUIRE_CONNECT=1`` (the CI job) turns that skip into a failure.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"

_CHILD = """
from pyspark.sql import SparkSession
from ducta.core.stages.runtime import run_on_spark

spark = SparkSession.builder.remote("local[2]").getOrCreate()
try:
    assert type(spark).__module__.startswith("pyspark.sql.connect")
    orders = spark.createDataFrame([(1, 10, "paid"), (2, 20, "open")], ["id", "cid", "status"])
    customers = spark.createDataFrame([(10, "north")], ["id", "region"])
    steps = [
        {"filter": "status = 'paid'"},
        {"lookup": {"with": "customers", "on": {"cid": "id"}, "columns": ["region"]}},
    ]
    frames = {"orders": orders, "customers": customers}
    first = run_on_spark(steps, frames, "orders")
    # A second node run in the same session must not change what the first one reads.
    other = {"orders": orders.filter("id = 2"), "customers": customers}
    second = run_on_spark(steps, other, "orders")
    assert [(r.id, r.region) for r in first.collect()] == [(1, "north")], first.collect()
    assert second.collect() == []
finally:
    spark.stop()
print("CONNECT-OK")
"""


def _unavailable() -> str:
    for module in ("pyspark", "grpc", "grpc_status", "google.rpc", "zstandard", "pyarrow"):
        try:
            if importlib.util.find_spec(module) is None:
                return f"{module} is not installed"
        except ModuleNotFoundError:
            return f"{module} is not installed"
    from importlib.metadata import version

    if int(version("pyspark").split(".")[0]) < 4:
        return "a local Spark Connect server needs Spark 4"
    return ""


@pytest.mark.spark
def test_steps_run_on_spark_connect(tmp_path):
    reason = _unavailable()
    if reason:
        if os.environ.get("DUCTA_REQUIRE_CONNECT") == "1":
            pytest.fail(f"DUCTA_REQUIRE_CONNECT is set but {reason}")
        pytest.skip(reason)
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [str(SRC), os.environ.get("PYTHONPATH")])),
        "PYSPARK_PYTHON": sys.executable,
        "PYSPARK_DRIVER_PYTHON": sys.executable,
    }
    # A classic session started by an earlier test leaves these behind.
    for name in ("SPARK_REMOTE", "SPARK_CONNECT_MODE_ENABLED", "PYSPARK_GATEWAY_PORT",
                 "PYSPARK_GATEWAY_SECRET"):  # fmt: skip
        env.pop(name, None)
    done = subprocess.run(
        [sys.executable, "-c", _CHILD],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "CONNECT-OK" in done.stdout, (done.stdout + done.stderr)[-4000:]
