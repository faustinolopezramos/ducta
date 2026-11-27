"""Who ran what, and which sensitive data it read: audit and certificates.

Data governance review (2026-11-20): every finding, proven first, then fixed.

G1  An environment name in other letters (``PROD``) got the ``prod`` configuration but
    passed every protected-environment guard.
G2  ``POST /api/quality/run`` read any workspace file, prod's and PII columns included.
G3  A snapshot test copied prod rows, PII unmasked, into ``tests/fixtures``.
G4  A developer deleted a protected environment's quality reports.
G5  AI proposals measured prod without the permission; PII extremes reached the model.
G6  ``metadata.pii`` naming no column masked nothing, silently; downstream PII undeclared.
G7  Outputs that leave the project were never asked for an owner; ``ducta check`` was silent.
G8  Allowed reads of prod rows / PII left no audit trace; certificates did not say who.
G9  A protected run's logs, errors and diagnosis: kept visible to whoever sees the run
    (debugging prod is the job), their reads audited.

Balanced the same day so security does not cost the experience: operators may tidy prod's
quality reports, fixtures keep each value's kind, ``ducta check`` sums advice up per kind,
and reads are only tracked when auth is on (the audit needs it).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.server.governance_support import (
    _user,
    project,  # noqa: F401 — pytest fixtures, used by name
)


def test_allowed_sensitive_reads_are_noted_for_the_audit(project):
    from ducta_server.services.data_access import DATA_READS, check_can_read_rows, hidden_columns

    reads: list = []
    token = DATA_READS.set(reads)
    try:
        check_can_read_rows(_user("data.read.protected"), "PROD", project)
        check_can_read_rows(_user("data.read.protected"), "dev", project)
        hidden_columns(_user("data.read.pii"), project, "dev", "source_data")
    finally:
        DATA_READS.reset(token)
    assert reads == [
        {"kind": "protected_rows", "env": "PROD"},
        {"kind": "pii", "env": "dev", "dataset": "source_data", "columns": ["category"]},
    ]


def test_audit_entries_carry_the_data_reads(tmp_path):
    from ducta_server.utils.audit import write_audit_entry

    log = tmp_path / "audit.log"
    write_audit_entry(
        user_id="u1", username="ana", method="GET", path="/x", status_code=200,
        audit_log_path=log, data_reads=[{"kind": "protected_rows", "env": "prod"}],
    )  # fmt: skip
    entry = json.loads(log.read_text())
    assert entry["method"] == "GET" and entry["data_reads"][0]["env"] == "prod"


def test_certificates_say_who_started_the_run():
    from ducta.core.certificate import _started_by

    by_server = _started_by(SimpleNamespace(started_by={"via": "server", "user_id": "u1"}))
    assert by_server == {"via": "server", "user_id": "u1"}
    assert _started_by(SimpleNamespace(started_by={"via": "server", "user_id": None})) == {
        "via": "server"
    }
    assert _started_by(SimpleNamespace())["via"] == "cli"


def test_server_runs_mark_the_user_on_the_context():
    from ducta_server.execution.runner import RunSpec, mark_started_by

    ctx = SimpleNamespace()
    mark_started_by(
        ctx, RunSpec(source_path=Path("."), pipeline_name="p", env="dev", started_by="u7")
    )
    assert ctx.started_by == {"via": "server", "user_id": "u7"}


@pytest.mark.parametrize("env", ["prod", "PROD"])
def test_protected_run_output_stays_visible_and_is_audited(project, env):
    from ducta_server.routes.execution import note_protected_run_output
    from ducta_server.services.data_access import DATA_READS

    record = SimpleNamespace(id="e1", env=env, project_id=None)
    note_protected_run_output(record, root=project)  # auth off: nothing, no error
    reads: list = []
    token = DATA_READS.set(reads)
    try:
        note_protected_run_output(record, root=project)
        note_protected_run_output(SimpleNamespace(id="e2", env="dev"), root=project)
    finally:
        DATA_READS.reset(token)
    assert reads == [{"kind": "protected_run_output", "env": env, "execution": "e1"}]
