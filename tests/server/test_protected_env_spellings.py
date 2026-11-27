"""A protected environment is protected however it is spelt.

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

import pytest
from fastapi import HTTPException

from ducta.project_store.governance import is_protected
from tests.server.governance_support import (
    _as,
    _user,
    project,  # noqa: F401 — pytest fixtures, used by name
)


@pytest.mark.parametrize("env", ["prod", "PROD", "Prod", "production", "PRODUCTION"])
def test_every_spelling_of_prod_is_protected(env):
    assert is_protected(env, protected=["prod", "production"])


def test_sandboxes_resolve_as_the_configuration_does():
    assert is_protected("sandbox_juan", protected=["sandbox"])  # gets sandbox's block
    assert not is_protected("sandbox_pedro", protected=["sandbox_juan"])
    assert not is_protected("dev", protected=["prod"])
    assert not is_protected("", protected=["prod"])


@pytest.mark.parametrize("env", ["PROD", "Production"])
def test_a_developer_cannot_reach_prod_by_spelling_it_otherwise(project, env):
    from ducta_server.services.governance import check_can_run

    with pytest.raises(HTTPException) as e:
        check_can_run(_user("pipeline.execute"), env, project)
    assert e.value.status_code == 403
    resp = _as("developer").get(
        "/api/projects/proj/datasets/bronze.etl.raw_data/preview",
        params={"source": str(project), "env": env, "limit": 2},
    )
    assert resp.status_code == 403, resp.text


def test_sentinel_never_acts_in_prod_spelt_otherwise(tmp_path):
    from ducta.ai.agents.sentinel.policy import may_act

    settings = SimpleNamespace(
        policy=SimpleNamespace(enabled=True, environments=["dev", "PROD"], pipelines=["*"]),
        protected=["prod"],
    )
    ok, why = may_act(tmp_path, settings, "PROD", "etl")
    assert not ok and "protected" in why
