"""Answers cut short or too large for the model's window.

AI adoption review (2026-10-23): measurement, cost, robustness, policy, structure.
"""

from __future__ import annotations

import pytest

from ducta.ai.config import AIConfig
from ducta.ai.errors import AIConfigError
from tests.ai.adoption_support import Canned
from tests.ai.test_builder import _project


def test_an_explanation_cut_short_says_so(tmp_path):
    from ducta.ai.explain import EXPLAIN_PROMPT, explain_failure
    from ducta.ai.loop import prompt_version

    diagnosis = {"kind": "code", "title": "KeyError", "message": "KeyError: 'x'"}
    out = explain_failure(_project(tmp_path), diagnosis, "", Canned(("a", True), ("b", True)))
    assert out.text.startswith("b") and "cut off" in out.text
    assert out.prompt_version == prompt_version(EXPLAIN_PROMPT)
    assert out.usage["input_tokens"] == 200


def test_an_explanation_that_cannot_fit_a_small_window_is_refused_before_asking(tmp_path):
    from ducta.ai.explain import explain_failure

    provider = Canned("never")
    provider.config = AIConfig(
        provider="ollama", model="m", base_url="http://localhost:1/v1", context_tokens=2000
    )
    diagnosis = {"kind": "code", "title": "t", "message": "m"}
    with pytest.raises(AIConfigError, match="context window"):
        explain_failure(_project(tmp_path), diagnosis, "x" * 9000, provider)
    assert provider.calls == []


def test_a_pipeline_review_tries_again_when_its_answer_cannot_be_read(tmp_path):
    from ducta.ai.pipeline_review import review_pipeline

    answer = "```yaml\nfindings: []\nideas: [a node that counts orders]\n```"
    review = review_pipeline(_project(tmp_path), "etl", Canned("sorry", answer))
    assert review.notes == "" and review.ideas == ["a node that counts orders"]
    assert review.usage["input_tokens"] == 200 and review.prompt_version


def test_a_node_review_notes_a_cut_answer(tmp_path):
    from ducta.ai.review import review_node

    review = review_node(_project(tmp_path), "etl", "etl.clean", Canned(("x", True), ("y", True)))
    assert "cut off" in review.notes
