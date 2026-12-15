"""A reproduction and a sample run, end to end with the real CLI and Spark.

Each command runs in its own interpreter (as a user runs it), so no Spark
context is shared with the rest of the suite.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("pyspark", minversion="3.5")

SRC = str(Path(__file__).resolve().parents[2] / "src")
#: The server's tree too: the sample-run test drives its `redirect_to_scratch`.
SERVER_SRC = str(Path(__file__).resolve().parents[2] / "server" / "src")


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


def _files(root: Path) -> dict:
    """``{path: mtime}`` of every data file outside Ducta's own folders."""
    return {
        str(p): p.stat().st_mtime_ns
        for p in root.rglob("part-*")
        if ".ducta" not in p.relative_to(root).parts
    }


def _certificates(project: Path) -> list:
    runs = project / "data" / "base" / ".ducta" / "runs"
    return [json.loads(p.read_text()) for p in runs.glob("*/certificate.json")]


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    from ducta.console.templates import TemplateGenerator, TemplateType

    root = tmp_path_factory.mktemp("repro") / "p"
    TemplateGenerator(root).generate_project(TemplateType.MEDALLION_BASIC, "p")
    run = _ducta(root, "start", "--pipeline", "etl", "--start-date", "2026-01-01",
                 "--end-date", "2026-01-31")  # fmt: skip
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    return root


def test_a_reproduction_never_touches_the_real_datasets(project):
    (original,) = _certificates(project)
    assert original["run_window"] == {"start_date": "2026-01-01", "end_date": "2026-01-31"}
    before = _files(project / "data")

    run = _ducta(project, "certify", "verify", "--run-id", original["run_id"], "--reproduce")

    out = run.stdout + run.stderr
    assert run.returncode == 0, out[-3000:]
    assert "Reproducible: all 3 output(s)" in out
    assert _files(project / "data") == before  # same files, not rewritten
    reproduced = project / "data" / "base" / ".ducta" / "reproduce" / original["run_id"]
    assert any(reproduced.rglob("part-*"))
    (copy,) = [c for c in _certificates(project) if c.get("reproduction_of")]
    assert copy["reproduction_of"] == original["run_id"]
    assert copy["run_window"] == original["run_window"]  # the run's dates, not none
