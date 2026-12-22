"""Streams and hybrids end to end with the CLI and Spark (review of 2026-12-09).

Each case reproduces a live run that was wrong while every unit test passed:

* two hybrid pipelines that share nothing excluded each other (exit 7: "output
  'format' is locked");
* a hybrid whose stream failed printed "completed successfully" and wrote no
  certificate;
* SIGTERM on a running stream exited 0;
* a node cut off by its timeout was missing from the certificate's ``nodes``.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import List

import pytest

pytest.importorskip("pyspark", minversion="3.5")

SRC = str(Path(__file__).resolve().parents[2] / "src")
# `sys.exit(main())`, as the `ducta` console script does: `main()` alone exits 0.
_CLI = [
    sys.executable,
    "-c",
    "import sys; from ducta.console.wrapper import main; sys.exit(main())",
]


def _env() -> dict:
    return {**os.environ, "PYTHONPATH": os.pathsep.join([SRC, os.environ.get("PYTHONPATH", "")])}


def _ducta(project: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*_CLI, *args], cwd=project, env=_env(), capture_output=True, text=True, timeout=600
    )


def _start(project: Path, *args: str) -> subprocess.Popen:
    return subprocess.Popen(
        [*_CLI, *args],
        cwd=project,
        env=_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _project(root: Path, kind: str) -> Path:
    from ducta.console.templates import TemplateGenerator, TemplateType

    TemplateGenerator(root).generate_project(TemplateType[kind], "p")
    return root


def _certificates(project: Path, env: str = "dev") -> List[dict]:
    runs = sorted(
        (project / "data" / env / ".ducta" / "runs").glob("*/certificate.json"),
        key=lambda p: p.stat().st_mtime,
    )
    return [json.loads(p.read_text()) for p in runs]


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text, (path, old)
    path.write_text(text.replace(old, new))


def test_two_hybrids_that_share_nothing_run_side_by_side(tmp_path):
    project = _project(tmp_path / "h", "HYBRID_BASIC")
    first = project / "pipelines" / "orders.yaml"
    second = project / "pipelines" / "orders_b.yaml"
    text = first.read_text()
    for old, new in (
        ("silver.shop.products", "silver.shop.products_b"),
        ("orders_enriched", "orders_b"),
        ("build_products:", "build_products_b:"),
        ("enrich_orders:", "enrich_b:"),
    ):
        text = text.replace(old, new)
    second.write_text(text)
    catalog = project / "catalog.yaml"
    if not catalog.exists():
        catalog = project / "catalog" / "silver.yaml"
    with catalog.open("a") as handle:
        handle.write("\nsilver.shop.products_b:\n  description: a copy\n")
        # The stream writes a catalog dataset: the copy writes its own.
        handle.write(
            "\ngold.shop.orders_b:\n  description: a copy\n  format: parquet\n"
            "  path: ${paths.output}/${env}/gold/shop/orders_b\n"
        )
    # The first run holds its locks while the second starts.
    _replace(
        project / "pipelines" / "orders.py",
        "    return cleaned\n",
        "    import time; time.sleep(8)\n    return cleaned\n",
    )

    a = _start(project, "start", "-e", "dev", "-p", "orders")
    time.sleep(6)
    b = _ducta(project, "start", "-e", "dev", "-p", "orders_b")
    a_out, _ = a.communicate(timeout=600)

    assert b.returncode == 0, b.stdout[-2000:] + b.stderr[-2000:]
    assert a.returncode == 0, a_out[-2000:]


def test_a_hybrid_whose_stream_fails_fails_and_is_certified(tmp_path):
    project = _project(tmp_path / "f", "HYBRID_BASIC")
    _replace(
        project / "pipelines" / "orders.py",
        '.select("order_id", "product_id", "category", "quantity", "revenue", "ts")',
        '.select("order_id", "product_id", "category", "quantity", "revenue", "ts")'
        '.withColumn("boom", F.raise_error(F.lit("stream boom")))',
    )
    # No restarts: the failure is final at once.
    _replace(
        project / "ducta.yaml",
        "settings:\n",
        "settings:\n  streaming_restart_max_attempts: 0\n",
    )

    run = _ducta(project, "start", "-e", "dev", "-p", "orders")
    out = run.stdout + run.stderr

    assert run.returncode == 4, out[-3000:]
    assert "completed successfully" not in out
    certificates = _certificates(project)
    assert certificates, "the run left no certificate"
    assert certificates[-1]["status"] == "failed"


def test_sigterm_on_a_stream_exits_143_and_certifies_the_stop(tmp_path):
    project = _project(tmp_path / "s", "STREAMING_BASIC")
    run = _start(project, "start", "-e", "dev", "-p", "events_stream")
    time.sleep(30)

    again = _ducta(project, "start", "-e", "dev", "-p", "events_stream")
    run.send_signal(signal.SIGTERM)
    out, _ = run.communicate(timeout=300)

    assert again.returncode == 7, again.stdout[-2000:]  # the same sinks are locked
    assert run.returncode == 143, out[-3000:]
    assert _certificates(project)[-1]["status"] == "success"


def test_a_timed_out_node_is_in_the_certificate(tmp_path):
    project = _project(tmp_path / "t", "MEDALLION_BASIC")
    _replace(
        project / "pipelines" / "etl.py",
        '    logger.info("Bronze: landed',
        '    import time; time.sleep(8)\n    logger.info("Bronze: landed',
    )
    _replace(
        project / "pipelines" / "etl.yaml",
        "    run: pipelines.etl:extract\n",
        "    run: pipelines.etl:extract\n    timeout_seconds: 2\n",
    )

    run = _ducta(project, "start", "-p", "etl")

    assert run.returncode == 4, run.stdout[-2000:]
    certificate = _certificates(project, "base")[-1]
    nodes = [(n["name"], n["status"]) for n in certificate["nodes"]]
    assert nodes == [("extract", "failed")]
    assert certificate["evidence_complete"] is False


def test_ctrl_c_on_a_sync_stream_certifies_the_stop_with_its_nodes(tmp_path):
    """`--mode sync` sealed the certificate at the interrupt: "failed", no node (12-18)."""
    project = _project(tmp_path / "c", "STREAMING_BASIC")
    run = _start(project, "stream", "run", "-e", "dev", "-p", "events_stream", "--mode", "sync")
    time.sleep(30)

    run.send_signal(signal.SIGINT)
    out, _ = run.communicate(timeout=300)

    assert run.returncode == 0, out[-3000:]
    certificate = _certificates(project)[-1]
    assert certificate["status"] == "success", certificate.get("error")
    assert sorted(n["name"] for n in certificate["nodes"]) == ["clean_events", "ingest_events"]


def test_a_stream_stopped_by_a_failed_node_is_journaled_as_a_failure(tmp_path):
    """fail_on_error stops the stream; its journal said a clean "stopped" (12-18)."""
    project = _project(tmp_path / "f", "STREAMING_BASIC")
    with open(project / "pipelines" / "transforms.py", "a") as f:
        f.write("\n\ndef broken(df):\n    raise ValueError('broken on purpose')\n")
    _replace(
        project / "pipelines" / "events_stream.yaml",
        "run: pipelines.transforms:clean_events",
        "run: pipelines.transforms:broken",
    )

    run = _ducta(project, "stream", "run", "-e", "dev", "-p", "events_stream")

    assert run.returncode == 4, run.stdout[-3000:]
    assert _certificates(project)[-1]["status"] == "failed"
    status = _ducta(project, "stream", "status", "-e", "dev")
    line = next(x for x in status.stdout.splitlines() if "events_stream" in x)
    assert line.lstrip().startswith("!") and "partial_failure" in line, status.stdout
