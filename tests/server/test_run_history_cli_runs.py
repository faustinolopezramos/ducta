"""Runs started with the CLI appear in the server's run history.

UX review 2026-11-16: the history must agree with itself.

* Runs started from the CLI have a certificate and no server record: Runs and
  Certificates showed nothing while Health (reading certificates) showed them.
* A run a previous server left queued or running stayed "pending" forever.
* The stream page read "running" from the journal of a run that was over.
* With authentication off, the web app still asked for credentials.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from ducta_server.execution import cli_runs
from ducta_server.models.execution import (
    ExecutionStatus,
)
from tests.server.run_history_support import (
    NOW,
    _fresh_cache,  # noqa: F401 — pytest fixtures, used by name
    _manager,
    _record,
)


def _certificate(runs_dir, run_id, pipeline="silver.clean", status="success", started=NOW):
    run = runs_dir / run_id
    run.mkdir(parents=True)
    (run / "certificate.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "pipeline": pipeline,
                "status": status,
                "environment_name": "dev",
                "started_at": started.isoformat(),
                "ended_at": (started + timedelta(seconds=3)).isoformat(),
                "duration_seconds": 3.0,
                "error": None,
            }
        )
    )


class TestCliRuns:
    def test_a_certificate_becomes_a_cli_run(self, tmp_path, monkeypatch):
        runs = tmp_path / "runs"
        _certificate(runs, "abc123", status="failed")
        monkeypatch.setattr(cli_runs, "_runs_dirs", lambda _p: [("dev", runs)])

        [run] = cli_runs.project_cli_runs("batch", tmp_path, tmp_path)

        assert run.origin == "cli"
        assert run.id == run.certificate_run_id == "abc123"
        assert run.status == ExecutionStatus.FAILED
        assert run.env == "dev" and run.project_id == "batch"
        assert run.duration_seconds == 3.0

    def test_unfinished_and_unknown_statuses(self, tmp_path, monkeypatch):
        runs = tmp_path / "runs"
        _certificate(runs, "r1", status="running")
        _certificate(runs, "r2", status="something-new")
        monkeypatch.setattr(cli_runs, "_runs_dirs", lambda _p: [("dev", runs)])

        by_id = {r.id: r.status for r in cli_runs.project_cli_runs("batch", tmp_path, tmp_path)}

        assert by_id == {"r1": ExecutionStatus.INTERRUPTED, "r2": ExecutionStatus.FAILED}

    def test_a_directory_is_read_again_only_when_it_changes(self, tmp_path, monkeypatch):
        runs = tmp_path / "runs"
        _certificate(runs, "r1")
        monkeypatch.setattr(cli_runs, "_runs_dirs", lambda _p: [("dev", runs)])
        assert len(cli_runs.project_cli_runs("batch", tmp_path, tmp_path)) == 1

        _certificate(runs, "r2")

        assert len(cli_runs.project_cli_runs("batch", tmp_path, tmp_path)) == 2

    def test_listing_merges_cli_runs_without_duplicating_server_runs(self, tmp_path, monkeypatch):
        server_run = _record("exec-1", certificate_run_id="cert-1", workspace=str(tmp_path))
        mgr = _manager([server_run], None)
        cli = [
            _record("cert-1", origin="cli", certificate_run_id="cert-1"),
            _record(
                "cert-2",
                origin="cli",
                certificate_run_id="cert-2",
                started_at=NOW - timedelta(days=1),
            ),
        ]

        def fake(workspace, known):
            return [r for r in cli if r.id not in known]

        monkeypatch.setattr(cli_runs, "workspace_cli_runs", fake)
        monkeypatch.setattr("ducta_server.execution.manager_reads._project_ids", lambda _w: None)

        runs, total = mgr.list_executions_paginated(workspace=tmp_path)

        assert total == 2
        assert [(r.id, r.origin) for r in runs] == [("exec-1", "server"), ("cert-2", "cli")]

    def test_without_a_workspace_nothing_is_merged(self, monkeypatch):
        monkeypatch.setattr(
            cli_runs, "workspace_cli_runs", lambda *_a: pytest.fail("must not scan")
        )
        mgr = _manager([_record("exec-1")], None)

        _runs, total = mgr.list_executions_paginated()

        assert total == 1
