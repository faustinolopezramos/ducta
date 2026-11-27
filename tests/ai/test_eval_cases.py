"""`ducta ai eval` cases: the known ones, the template breaks, runs on copies.

AI adoption review (2026-10-23): measurement, cost, robustness, policy, structure.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import List

import pytest

from ducta.ai.errors import AIConfigError
from tests.ai.adoption_support import REMOTE, Canned


def test_eval_cases_are_known_and_unknown_ones_refused():
    from ducta.ai.evals import CASES, select

    assert len({c.id for c in CASES}) == len(CASES) >= 7
    assert [c.id for c in select(["review-pipeline"])] == ["review-pipeline"]
    with pytest.raises(AIConfigError, match="Unknown eval case"):
        select(["nope"])


def test_every_break_applies_to_the_template(tmp_path):
    import shutil

    from ducta.ai.evals import CASES, _break, make_template

    templates = {}
    for case in CASES:
        if case.breaks:
            if case.template not in templates:
                templates[case.template] = make_template(tmp_path, case.template)
            copy = tmp_path / case.id
            shutil.copytree(templates[case.template], copy)
            _break(copy, case)


def test_eval_runs_cases_on_copies_and_reports(tmp_path):
    from ducta.ai.evals import run_eval, select

    good_explanation = (
        "**What happened** transform failed.\n**Why** column amount_usd is missing.\n"
        "**What to do** use amount."
    )
    provider = Canned(
        "```yaml\nfindings: []\nideas: []\n```",
        good_explanation,
        "I cannot help with that.",  # the explanation case of the second run: no parts
        "still nothing",
    )
    seen: List[str] = []
    report = run_eval(
        provider,
        select(["review-pipeline", "explain-keyerror"]),
        on_result=lambda r: seen.append(r.case),
    )
    assert seen == ["review-pipeline", "explain-keyerror"]
    assert report.passed == 2 and report.summary()["pass_rate"] == 1.0
    assert report.summary()["usage"]["input_tokens"] == 200
    assert all(r.prompt_version for r in report.results)

    failed = run_eval(provider, select(["explain-keyerror"]))
    assert failed.passed == 0 and "no 'What happened' part" in failed.results[0].misses


def test_a_fix_case_passes_when_the_draft_repairs_the_template(tmp_path):
    from ducta.ai.evals import make_template, run_case, select

    case = select(["fix-wrong-dataset"])[0]
    root = make_template(tmp_path)
    original = (root / "pipelines" / "etl.yaml").read_text()
    answer = f"```yaml file=pipelines/etl.yaml\n{original}```\nThe input was misspelt."
    result = run_case(root, case, Canned(answer))
    assert result.passed, result.misses
    assert result.attempts == 1 and result.usage["input_tokens"] == 100


def test_the_eval_command_asks_before_sending_the_template_to_a_remote_model(monkeypatch):
    from ducta.console.commands import ai_cmds

    monkeypatch.setattr("ducta.ai.config.load_config", lambda: REMOTE)
    monkeypatch.setattr("ducta.ai.providers.make_provider", lambda config: Canned(config=config))
    monkeypatch.setattr(ai_cmds.sys.stdin, "isatty", lambda: False)
    ran: List[int] = []
    monkeypatch.setattr("ducta.ai.evals.run_eval", lambda *a, **k: ran.append(1))
    args = SimpleNamespace(ai_command="eval", case=None, out=None, yes=False, output_format="rich")
    assert ai_cmds.AICommands.handle(args) != 0 and ran == []
