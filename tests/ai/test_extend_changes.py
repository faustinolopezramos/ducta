"""What an extension counts as a change to existing nodes and names.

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
