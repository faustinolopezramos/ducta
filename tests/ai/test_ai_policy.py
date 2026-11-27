"""The project's `ai:` policy: off, local only, unreadable.

AI adoption review (2026-10-23): measurement, cost, robustness, policy, structure.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import List

import pytest

from ducta.ai.errors import AIPolicyError
from tests.ai.adoption_support import REMOTE, Canned
from tests.ai.test_builder import GOOD, _project


def _with_ai(root: Path, block: str) -> Path:
    path = root / "ducta.yaml"
    path.write_text(path.read_text() + block)
    return root


def test_ai_off_stops_every_feature_before_any_request(tmp_path):
    from ducta.ai.builder import fix
    from ducta.ai.explain import explain_failure
    from ducta.ai.pipeline_review import review_pipeline
    from tests.ai.new_draft import generate

    root = _with_ai(_project(tmp_path), "ai: {enabled: false}\n")
    provider = Canned(GOOD)
    for call in (
        lambda: generate(root, "totals", provider),
        lambda: fix(root, "etl", provider, note="n"),
        lambda: review_pipeline(root, "etl", provider),
        lambda: explain_failure(root, {"title": "t"}, "e", provider),
    ):
        with pytest.raises(AIPolicyError, match="ai.enabled: false"):
            call()
    assert provider.calls == []


def test_local_only_refuses_a_remote_model_and_accepts_a_local_one(tmp_path):
    from tests.ai.new_draft import generate

    root = _with_ai(_project(tmp_path), "ai: {remote: false}\n")
    with pytest.raises(AIPolicyError, match="only a local model") as e:
        generate(root, "totals", Canned(GOOD, config=REMOTE))
    assert e.value.http_status == 403
    assert generate(root, "totals", Canned(GOOD)).ok


def test_an_unreadable_ai_block_allows_nothing(tmp_path):
    from ducta.ai.policy import project_policy

    root = _with_ai(_project(tmp_path), "ai: {remote: maybe}\n")
    with pytest.raises(AIPolicyError, match="ai.remote"):
        project_policy(root)


def test_the_policy_is_read_even_when_the_project_does_not_validate(tmp_path):
    from ducta.ai.policy import project_policy

    root = _with_ai(_project(tmp_path), "ai: {remote: false}\n")
    (root / "pipelines" / "etl.yaml").write_text("nodes: [broken")
    assert project_policy(root).remote is False


def test_the_ai_block_is_part_of_the_project_schema(tmp_path):
    from ducta.setting.project.loader import validate_project

    root = _with_ai(_project(tmp_path), "ai: {enabled: true, remote: false}\n")
    assert validate_project(root).project.ai.remote is False


def test_sentinel_notes_a_project_that_turns_ai_off(tmp_path):
    from ducta.ai.agents.sentinel.propose import propose

    root = _with_ai(_project(tmp_path), "ai: {enabled: false}\n")
    notes: List[str] = []
    incident = SimpleNamespace(
        runbook="propose_fix",
        last_run_id="r",
        id="i",
        links={},
        note=lambda actor, kind, text: notes.append(text),
    )
    event = SimpleNamespace(run_id="r", error="boom", pipeline="etl")
    policy = SimpleNamespace(propose=SimpleNamespace(explain=True, fix_draft=True, remote=False))
    out = propose(root, incident, event, {"title": "t"}, policy, Canned(), requested=True)
    assert out == {"explanation": None, "draft": None}
    assert any("ai.enabled: false" in n for n in notes)
