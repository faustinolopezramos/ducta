"""Eval comparisons total only shared cases; a miss names its file; null_rate on no rows.

The AI maturity pass of 2026-11-20: the eval failures that repeated on every model.
"""

from __future__ import annotations


def _report(*results):
    from ducta.ai.evals import EvalReport

    return EvalReport("ollama", "m", "2026-11-20T00:00:00Z", list(results))


def _result(case: str, passed: bool):
    from ducta.ai.evals import EvalResult

    return EvalResult(case, "new", passed, 1.0, runs=1, passes=int(passed))


def test_compare_totals_only_the_cases_both_reports_ran() -> None:
    from ducta.ai.evals import compare

    a = _report(_result("x", True), _result("y", True))
    b = _report(_result("x", True), _result("z", False))
    out = compare(a, b)
    assert out["common_cases"] == 1
    assert out["pass_rate"] == 0  # x passed in both; y and z are not totals


def test_compare_with_no_case_in_common_has_nothing_to_total() -> None:
    from ducta.ai.evals import compare

    out = compare(_report(_result("x", True)), _report(_result("z", False)))
    assert out["common_cases"] == 0 and out["pass_rate"] == 0


def test_an_eval_miss_names_the_file_it_is_in() -> None:
    from ducta.ai.evals import _with_file

    assert _with_file({"file": "catalog.yaml", "message": "duplicate key"}) == (
        "catalog.yaml: duplicate key"
    )
    assert _with_file({"file": "a.yaml", "message": "a.yaml: bad"}) == "a.yaml: bad"
    assert _with_file({"message": "bad"}) == "bad"


def test_null_rate_holds_on_no_rows() -> None:
    from types import SimpleNamespace

    from ducta.check.checks.structural import NullRateCheck

    adapter = SimpleNamespace(get_columns=lambda: ["a"], count=lambda: 0)
    result = NullRateCheck()._run_impl(None, SimpleNamespace(threshold=0.0, columns=None), adapter)
    assert result.passed
