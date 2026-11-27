"""The Architect asks its questions once.

AI review 2026-11-19: what a real-model evaluation showed.

* An answer's output limit can be set (``max_output_tokens``): an OpenAI-compatible
  server's own default (often 4096) cut every pipeline review off.
* An evaluation tells a run the model never answered (429, timeout) from one that
  fell short, and leaves the first out of the pass rate.
* Architect's questions are answered once in an evaluation; a revision's column is
  looked for in the code too.
* An extension's answer holds only what it adds; Ducta puts it into the files.
* A review's answer is read from whichever block holds it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


from tests.ai.eval_support import BLUEPRINT, DAILY, DAILY_REVISED, Canned  # noqa: E402
from tests.ai.provider_limits_support import _home  # noqa: F401 — pytest fixtures, used by name

pytestmark = pytest.mark.usefixtures("_home")


QUESTIONS = "```yaml questions\nquestions:\n  - What should the new dataset be called?\n```"


def test_architect_questions_are_answered_once(tmp_path):
    from ducta.ai.evals import make_template, run_case, select

    root = make_template(tmp_path)
    result = run_case(root, select(["architect-plan"])[0], Canned(QUESTIONS, BLUEPRINT))
    assert result.passed, result.misses


def test_architect_asking_again_fails(tmp_path):
    from ducta.ai.evals import make_template, run_case, select

    root = make_template(tmp_path)
    result = run_case(root, select(["architect-plan"])[0], Canned(QUESTIONS, QUESTIONS))
    assert result.status == "failed"
    assert result.misses == ["asked questions again after they were answered"]


def test_a_revision_column_in_the_intent_counts(tmp_path):
    # `ai new` drafts an intent: the column a revision adds is in it, not in code.
    from ducta.ai.evals import make_template, run_case, select

    root = make_template(tmp_path)
    result = run_case(root, select(["revise-draft"])[0], Canned(DAILY, DAILY_REVISED))
    assert result.passed, result.misses
