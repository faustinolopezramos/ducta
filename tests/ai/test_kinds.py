"""Every kind of draft, and every kind of AI job, is declared once."""

from __future__ import annotations

import re
import typing
from pathlib import Path

import pytest

from ducta.ai.errors import AIConfigError
from ducta.ai.kinds import KINDS, kind_of

UI = Path(__file__).resolve().parents[2] / "server" / "ui" / "src" / "api" / "aiApi.ts"


def test_every_draft_kind_the_web_app_knows_has_its_rules():
    union = re.search(r'kind: ("new"[^;]+);', UI.read_text(encoding="utf-8"))
    assert union, "AIDraftSummary.kind not found in aiApi.ts"
    assert set(re.findall(r'"(\w+)"', union.group(1))) == set(KINDS)


def test_an_unknown_kind_is_refused_not_treated_as_another():
    with pytest.raises(AIConfigError, match="'something-else' is not a kind of draft"):
        kind_of("something-else")
    assert all(kind_of(name) is rule for name, rule in KINDS.items())


def test_only_an_intent_draft_may_write_intent_files():
    assert [k for k, v in KINDS.items() if v.writes_intent_files] == ["intent"]


def test_every_job_kind_runs_something():
    pytest.importorskip("fastapi")
    from ducta_server.routes import ai

    kinds = set(typing.get_args(ai.JobRequest.model_fields["kind"].annotation))
    assert kinds == set(ai._DRAFT_JOBS) | set(ai._RESULT_JOBS)
    assert not set(ai._DRAFT_JOBS) & set(ai._RESULT_JOBS)
