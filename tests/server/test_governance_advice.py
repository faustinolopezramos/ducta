"""Governance warnings and advice in `ducta check`.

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
import subprocess
import sys
from types import SimpleNamespace

from ducta.project_store.governance import governance_problems, known_columns
from tests.server.governance_support import project  # noqa: F401 — pytest fixtures, used by name


def _problems(root):
    from ducta.setting.project.loader import validate_project

    return {(p.code, p.dataset or p.pipeline) for p in governance_problems(validate_project(root))}


def test_governance_warnings_cover_pii_and_outputs_that_leave(project):
    catalog = project / "catalog.yaml"
    catalog.write_text(catalog.read_text().replace("pii: [category]", "pii: [categroy]"))
    found = _problems(project)
    assert ("governance.pii_unknown_column", "source_data") in found
    # gold leaves the project (no pipeline here reads it): who owns it?
    assert ("governance.missing_owner", "gold.etl.final_output") in found
    # bronze is read within its own pipeline only: not an output to own
    assert ("governance.missing_owner", "bronze.etl.raw_data") not in found
    # built from a PII dataset, says nothing of its own
    assert ("governance.pii_downstream", "bronze.etl.raw_data") in found

    text = catalog.read_text().replace("pii: [categroy]", "pii: [category]")
    text = text.replace(
        "  description: Raw data landed by `extract` (bronze)\n",
        "  description: Raw data landed by `extract` (bronze)\n  metadata: {pii: []}\n",
    )
    catalog.write_text(text)
    found = _problems(project)
    assert not {c for c, _ in found} & {"governance.pii_unknown_column"}
    assert ("governance.pii_downstream", "bronze.etl.raw_data") not in found


def test_known_columns_read_ddl_and_contract():
    entry = SimpleNamespace(
        schema_def="id INT, `e mail` STRING, tags ARRAY<STRUCT<a: INT, b: STRING>>",
        quality=SimpleNamespace(checks={"cols": {"type": "schema", "expected_columns": ["x"]}}),
    )
    assert known_columns(entry) == ["id", "e mail", "tags", "x"]


def test_ducta_check_json_lists_governance(project):
    import os

    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    r = subprocess.run(
        [sys.executable, "-m", "ducta", "check", "--output-format", "json"],
        cwd=project, capture_output=True, text=True, env=env, timeout=300,
    )  # fmt: skip
    doc = json.loads(r.stdout[r.stdout.index("{") :])
    assert r.returncode == 0 and doc["ok"] is True
    codes = {p["code"] for p in doc["governance"]}
    assert "governance.missing_owner" in codes


def test_ducta_check_sums_advice_up_per_kind():
    from ducta.console.commands.config_cmds import _governance_summary
    from ducta.setting.problems import Problem

    def p(code, ds, severity="info"):
        return Problem(severity=severity, code=code, message=f"m {ds}", dataset=ds)

    lines = _governance_summary(
        [p("governance.missing_owner", f"d{i}") for i in range(5)]
        + [p("governance.pii_unknown_column", "src", "warning")]
    )
    assert lines[0] == ("warning", "m src")  # a mistake: shown as it is
    assert lines[1][1].startswith("5 pipeline(s) or dataset(s) without an owner")
    assert "d0, d1, d2 and 2 more" in lines[1][1]
    assert len(lines) == 3  # plus where the details are
