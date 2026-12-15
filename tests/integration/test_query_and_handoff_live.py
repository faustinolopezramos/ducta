"""A ``format: query`` dataset and in-memory handoff, end to end with the CLI and Spark.

Both were broken while every unit test passed: a query dataset was skipped as a
"missing input" (the Context held the format as an enum), and with
``in_memory_handoff`` a node after a dynamic partition overwrite got only the
partitions written in that run, with exit code 0 and nothing on the certificate.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("pyspark", minversion="3.5")

SRC = str(Path(__file__).resolve().parents[2] / "src")


def _ducta(project: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([SRC, os.environ.get("PYTHONPATH", "")])}
    return subprocess.run(
        [sys.executable, "-c", "from ducta.console.wrapper import main; main()", *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )


def _medallion(root: Path) -> Path:
    from ducta.console.templates import TemplateGenerator, TemplateType

    TemplateGenerator(root).generate_project(TemplateType.MEDALLION_BASIC, "p")
    return root


def _gold_categories(project: Path) -> set:
    rows = set()
    for part in (project / "data" / "base" / "gold" / "etl" / "final_output").glob("*.csv"):
        with part.open() as handle:
            rows |= {row["category"] for row in csv.DictReader(handle)}
    return rows


def _latest_certificate(project: Path) -> dict:
    runs = sorted(
        (project / "data" / "base" / ".ducta" / "runs").glob("*/certificate.json"),
        key=lambda p: p.stat().st_mtime,
    )
    return json.loads(runs[-1].read_text())


def test_a_query_dataset_runs(tmp_path):
    project = _medallion(tmp_path / "q")
    with (project / "catalog.yaml").open("a") as handle:
        handle.write(
            '\nnumbers:\n  format: query\n  query: "SELECT 1 AS x"\n'
            "\ngold.etl.numbers:\n  description: from a query\n"
        )
    with (project / "pipelines" / "etl.yaml").open("a") as handle:
        handle.write(
            "\n  numbers:\n    run: pipelines.etl:extract\n"
            "    inputs: {source_data: numbers}\n    outputs: [gold.etl.numbers]\n"
        )

    run = _ducta(project, "start", "--pipeline", "etl")

    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    written = list((project / "data" / "base" / "gold" / "etl" / "numbers").glob("*.csv"))
    assert written and "1" in written[0].read_text()


def test_handoff_after_a_partial_overwrite_reads_the_whole_dataset(tmp_path):
    project = _medallion(tmp_path / "h")
    config = project / "ducta.yaml"
    config.write_text(
        config.read_text().replace("settings:\n", "settings:\n  in_memory_handoff: true\n", 1)
    )
    catalog = project / "catalog.yaml"
    catalog.write_text(
        catalog.read_text().replace(
            "  description: Raw data landed by `extract` (bronze)\n",
            "  description: Raw data landed by `extract` (bronze)\n"
            "  write: {partition: [category], partition_overwrite: dynamic}\n",
        )
    )
    pipeline = project / "pipelines" / "etl.yaml"
    pipeline.write_text(
        pipeline.read_text().replace("row_count: {min: 400}", "row_count: {min: 1}")
    )

    first = _ducta(project, "start", "--pipeline", "etl")
    assert first.returncode == 0, (first.stdout + first.stderr)[-3000:]
    everything = _gold_categories(project)
    assert len(everything) > 1

    # The second run lands one category: bronze still holds every one of them.
    source = project / "data" / "input.csv"
    lines = source.read_text().splitlines()
    one = lines[1].split(",")[1]
    source.write_text("\n".join([lines[0], *[ln for ln in lines[1:] if f",{one}," in ln]]) + "\n")

    second = _ducta(project, "start", "--pipeline", "etl")

    assert second.returncode == 0, (second.stdout + second.stderr)[-3000:]
    assert _gold_categories(project) == everything
    inputs = set(_latest_certificate(project)["inputs"])
    assert {"bronze.etl.raw_data", "silver.etl.clean_data"} <= inputs
