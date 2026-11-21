"""
The AI maturity pass of 2026-11-20: the eval failures that repeated on every model.
"""

from __future__ import annotations

import yaml

from ducta.ai.extend import _complete_pipeline, _module_changes

PIPELINE = """\
description: etl
nodes:
  load:
    run: pipelines.etl:load
    inputs: {raw_data: bronze.etl.raw_data}
    outputs: [silver.etl.clean_data]
"""


def test_a_node_written_without_the_nodes_wrapper_is_taken_as_a_node() -> None:
    answer = """\
count_orders_per_category:
  run: pipelines.etl:count_orders_per_category
  inputs: {clean: silver.etl.clean_data}
  outputs: [gold.etl.orders_per_category]
"""
    full = yaml.safe_load(_complete_pipeline(PIPELINE, answer))
    assert set(full["nodes"]) == {"load", "count_orders_per_category"}
    assert "count_orders_per_category" not in full  # not left at the top level


def test_a_new_top_level_key_that_is_not_a_node_still_counts_as_a_change() -> None:
    full = yaml.safe_load(_complete_pipeline(PIPELINE, "requires_dates: true\n"))
    assert full["requires_dates"] is True  # visible to existing_changes, not hidden


def test_importing_a_name_again_from_the_same_place_is_not_a_change() -> None:
    before = "from typing import Any\n\n\ndef load(df: Any) -> Any:\n    return df\n"
    after = (
        before + "\nfrom typing import Any, Dict\n\n\ndef count(df: Any) -> Dict:\n    return {}\n"
    )
    assert _module_changes("pipelines/etl.py", before, after) == []


def test_binding_an_existing_name_to_something_else_is_still_refused() -> None:
    before = "from typing import Any\n\n\ndef load(df: Any) -> Any:\n    return df\n"
    after = before + "\nfrom mylib import Any\n"
    problems = _module_changes("pipelines/etl.py", before, after)
    assert problems and "Any" in problems[0]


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
