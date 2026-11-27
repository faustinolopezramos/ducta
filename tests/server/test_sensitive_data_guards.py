"""Reading protected or PII data takes its permission, everywhere it is read.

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

from types import SimpleNamespace

import pandas as pd

from tests.server.governance_support import (
    _as,
    project,  # noqa: F401 — pytest fixtures, used by name
)


def _run_checks(role, root, checks):
    return _as(role).post(
        "/api/quality/run",
        params={"source": str(root)},
        json={"input_path": "data/input.csv", "format": "csv", "checks": checks},
    )


def test_quality_run_takes_the_guards_of_the_data_it_reads(project):
    # data/input.csv is source_data's path in prod too.
    assert _run_checks("developer", project, {"row_count": {"min": 1}}).status_code == 403
    on_pii = {"duplicates": {"columns": ["category"], "max_duplicate_rate": 1}}
    resp = _run_checks("operator", project, on_pii)
    assert resp.status_code == 403 and "metadata.pii" in resp.json()["message"]
    assert _run_checks("operator", project, {"range": {"column": "amount"}}).status_code == 200
    assert _run_checks("admin", project, on_pii).status_code == 200


def test_snapshot_fixtures_take_the_rows_permission_and_hide_pii(project):
    body = {"env": "prod", "rows": 5}
    url = "/api/projects/proj/nodes/extract/tests/snapshot"
    resp = _as("developer").post(url, params={"source": str(project)}, json=body)
    assert resp.status_code == 403, resp.text
    assert not (project / "tests/fixtures").exists()

    resp = _as("admin").post(url, params={"source": str(project)}, json=body)
    assert resp.status_code == 200, resp.text
    assert resp.json()["masked"] == {"source_data": ["category"]}
    fixture = pd.read_parquet(project / "tests/fixtures/extract/source_data.parquet")
    original = pd.read_csv(project / "data/input.csv").head(5)
    assert all(str(v).startswith("category_") for v in fixture["category"])
    # The same value, the same stand-in: duplicates and joins still behave.
    assert fixture["category"].nunique() == original["category"].nunique()
    assert list(fixture["amount"]) == list(original["amount"])


def test_mask_pii_keeps_each_values_kind_so_tests_still_run():
    from ducta.runs.node_tests import mask_pii

    df = pd.DataFrame(
        {
            "Email": ["ana@corp.com", None, "ana@corp.com"],
            "name": ["Ana", "Luis", None],
            "salary": [900, 1200, 900],
            "born": pd.to_datetime(["1990-01-02", None, "1980-05-06"]),
            "n": [1, 2, 3],
        }
    )
    out, masked = mask_pii(df, ["email", "name", "salary", "born"])
    assert masked == ["Email", "name", "salary", "born"]
    assert list(out["Email"]) == ["Email_1@example.invalid", None, "Email_1@example.invalid"]
    assert list(out["name"]) == ["name_1", "name_2", None]
    assert list(out["salary"]) == [1, 2, 1] and out["salary"].dtype == df["salary"].dtype
    assert out["born"].dtype == df["born"].dtype and pd.isna(out["born"][1])
    assert "1990" not in str(out["born"][0]) and list(out["n"]) == [1, 2, 3]
    assert list(df["Email"]) == ["ana@corp.com", None, "ana@corp.com"]  # caller's frame kept


def test_deleting_prod_quality_reports_takes_the_write_permission(project):
    from ducta.check.engine import ValidationPhaseRunner
    from ducta.runs.context import normalize_execution_context_paths
    from ducta_server.workspace.manager import WorkspaceManager

    ctx = WorkspaceManager(project).load_context("prod")
    normalize_execution_context_paths(ctx, project)
    ValidationPhaseRunner(context=ctx, fail_fast=False).run(
        dataset_name="gold.etl.final_output",
        df=pd.DataFrame({"a": [1]}),
        config={"checks": {"row_count": {"min": 1}}},
    )
    params = {"source": str(project), "env": "prod"}
    listed = _as("developer").get(
        "/api/quality/reports/gold.etl.final_output", params={**params, "all": True}
    )
    [run_id] = listed.json()["run_ids"]
    url = f"/api/quality/reports/gold.etl.final_output/{run_id}"
    # Whoever operates prod may tidy its reports (audited); a developer may not.
    for role, status in (("developer", 403), ("operator", 204)):
        assert _as(role).delete(url, params=params).status_code == status


def test_ai_quality_facts_carry_no_extremes_of_pii_columns():
    from ducta.ai.proposals import QualityFacts, _column_facts, _quality_problems

    col = SimpleNamespace(
        name="Salary", kind="numeric", null_rate=0.0, distinct_count=3,
        is_key_candidate=False, minimum=10.0, maximum=99.0,
    )  # fmt: skip
    other = SimpleNamespace(**{**vars(col), "name": "amount"})
    facts = _column_facts(SimpleNamespace(columns=[col, other]), ["salary"])
    assert "min" not in facts[0] and facts[1]["min"] == 10.0

    qf = QualityFacts("p", "f", "n", "ds", "dev", None, columns=facts, pii=["salary"])
    problems = _quality_problems({"checks": {"range": {"column": "Salary", "max": 1}}}, qf)
    assert any("personal data" in p for p in problems)


def test_ai_jobs_measuring_prod_take_the_rows_permission(project):
    resp = _as("developer").post(
        "/api/projects/proj/ai/jobs",
        params={"source": str(project)},
        json={"kind": "quality", "pipeline": "etl", "node": "extract", "env": "PROD"},
    )
    assert resp.status_code == 403, resp.text
    assert "data.read.protected" in resp.json()["message"]
