"""An eval case the model never answered is an error, not a failure.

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

import shutil
import sys
from pathlib import Path

import httpx
import pytest

from ducta.ai.errors import AIError, AIProviderError
from ducta.ai.providers import (
    ChatMessage,
)

sys.path.insert(0, str(Path(__file__).parent))


from tests.ai.eval_support import DAILY, Canned  # noqa: E402
from tests.ai.provider_limits_support import (
    _home,  # noqa: F401 — pytest fixtures, used by name
    _openai,
)

pytestmark = pytest.mark.usefixtures("_home")


class Unreachable(Canned):
    def complete(self, system, messages):
        raise AIProviderError(
            "https://api.groq.com is limiting requests (HTTP 429): Rate limit reached in "
            "organization `org_01j7rqefn7eagbtatx54dh1h42`"
        )


def test_provider_failures_are_provider_errors():
    def handler(request):
        return httpx.Response(429, json={"error": "slow down"})

    with pytest.raises(AIProviderError):
        _openai(handler).complete("s", [ChatMessage("user", "q")])
    # Still an AIError: callers that catch those are unchanged.
    assert issubclass(AIProviderError, AIError)


def test_an_unanswered_case_is_an_error_and_stays_out_of_the_pass_rate(tmp_path):
    from ducta.ai.evals import EvalReport, make_template, run_case, select

    root = make_template(tmp_path)
    unanswered = run_case(root, select(["explain-keyerror"])[0], Unreachable())
    assert unanswered.status == "error" and unanswered.errors == 1 and not unanswered.passed
    # The account id a provider puts in its message is not kept.
    assert "org_01j7" not in unanswered.misses[0] and "org_…" in unanswered.misses[0]

    shutil.rmtree(root)
    root = make_template(tmp_path)
    passed = run_case(root, select(["new-gold-daily"])[0], Canned(DAILY))
    report = EvalReport("ollama", "fake", "2026-11-19T00:00:00+00:00", [passed, unanswered])
    summary = report.summary()
    assert summary["errors"] == ["explain-keyerror"]
    assert summary["measured"] == 1 and summary["pass_rate"] == 1.0
    assert report.to_dict()["results"][1]["status"] == "error"


def test_merged_runs_keep_the_errors_and_a_failure_wins():
    from ducta.ai.evals import EvalResult, _merge

    ok = EvalResult("c", "new", True, 1.0, passes=1)
    error = EvalResult("c", "new", False, 1.0, errors=1)
    failed = EvalResult("c", "new", False, 1.0)
    assert _merge([ok, error]).status == "error" and not _merge([ok, error]).flaky
    assert _merge([ok, error, failed]).status == "failed"
    assert _merge([ok, ok]).status == "passed"


def test_compare_calls_an_unanswered_side_inconclusive():
    from ducta.ai.evals import EvalReport, EvalResult, compare

    a = EvalReport("p", "m", "1", [EvalResult("c", "new", False, 1.0, errors=1)])
    b = EvalReport("p", "m", "2", [EvalResult("c", "new", True, 1.0, passes=1)])
    (case,) = compare(a, b)["cases"]
    assert case["change"] == "inconclusive" and case["a"] == "0/1 (1 unanswered)"


def test_a_report_from_before_errors_were_counted_still_loads():
    from ducta.ai.evals import EvalReport

    old = {
        "provider": "openai_compatible",
        "model": "m",
        "created_at": "2026-10-25T01:38:46+00:00",
        "results": [
            {"case": "x", "kind": "new", "passed": False, "seconds": 1.0, "runs": 3, "passes": 2}
        ],
    }
    report = EvalReport.from_dict(old)
    assert report.results[0].errors == 0 and report.results[0].status == "failed"
    assert report.summary()["measured"] == 1
