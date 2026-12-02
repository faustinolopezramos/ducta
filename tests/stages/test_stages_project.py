"""ADR acceptance: the sample ETL rewritten with declarative steps runs, passes its
quality gates and is certified — on the pandas engine (no JVM)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
import yaml

pytest.importorskip("duckdb")
SRC = Path(__file__).resolve().parents[2] / "src"

TRANSFORM_STEPS = [
    {"deduplicate": {"keys": ["order_id", "category", "amount", "order_date"]}},
    {"filter": ["order_id IS NOT NULL", "category IS NOT NULL", "amount IS NOT NULL",
                "order_date IS NOT NULL", "amount >= 0"]},
]  # fmt: skip
LOAD_STEPS = [
    {"aggregate": {"by": ["category"], "measures": {
        "order_count": "count(*)", "total_amount": "round(sum(amount), 2)",
        "avg_amount": "round(avg(amount), 2)"}}},
]  # fmt: skip


def _ducta(*args, cwd):
    env = {**os.environ, "PYTHONPATH": str(SRC), "MLFLOW_DISABLE_AGENT_HINT": "1"}
    return subprocess.run(
        [sys.executable, "-m", "ducta", *args], cwd=cwd, env=env, capture_output=True,
        text=True, timeout=300,
    )  # fmt: skip


def test_the_sample_etl_runs_on_declarative_steps(tmp_path):
    made = _ducta("init", "project", "--name", "shop", cwd=tmp_path)
    assert made.returncode == 0, made.stdout + made.stderr
    project = tmp_path / "shop"
    config = project / "ducta.yaml"
    config.write_text(
        config.read_text().replace("  mode: local", "  engine: pandas\n  mode: local", 1)
    )

    path = project / "pipelines" / "etl.yaml"
    pipeline = yaml.safe_load(path.read_text())
    for name, steps in (("transform", TRANSFORM_STEPS), ("load", LOAD_STEPS)):
        node = pipeline["nodes"][name]
        node.pop("run")
        node["steps"] = steps
    path.write_text(yaml.safe_dump(pipeline, sort_keys=False))

    checked = _ducta("check", "-e", "dev", cwd=project)
    assert checked.returncode == 0, checked.stdout[-3000:] + checked.stderr[-3000:]
    run = _ducta("start", "-p", "etl", "-e", "dev", cwd=project)
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-4000:]

    data = project / "data" / "dev"
    assert pd.read_parquet(data / "silver" / "etl" / "clean_data").shape[0] == 478
    (gold_file,) = (data / "gold" / "etl" / "final_output").glob("part-*.csv")
    gold = pd.read_csv(gold_file)
    assert len(gold) == 5 and list(gold.columns) == [
        "category",
        "order_count",
        "total_amount",
        "avg_amount",
    ]
    assert gold["order_count"].sum() == 478
    (certificate,) = (data / ".ducta" / "runs").glob("*/certificate.json")
    assert json.loads(certificate.read_text())["status"] == "success"
