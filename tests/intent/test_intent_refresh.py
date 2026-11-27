"""Refreshing a compiled intent keeps the hand-written code.

Found by running an intent end to end on the batch demo (2026-11-20):

- a changed rule was proved and locked while the pipeline kept the old one;
- a protected chain wrote its upstream pipelines, then stopped at a stale intent;
- ``intent new`` named datasets missing from the catalog without a word.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from ducta.ai.intent.render import refresh_pipeline
from ducta.ai.intent.spec import load_intent
from tests.intent.intent_refresh_support import _change_rule

from .conftest import GOOD_CODE, write_code


def _row_count(project: Path) -> dict:
    doc = yaml.safe_load((project / "pipelines" / "daily_store_sales.yaml").read_text())
    return doc["nodes"]["daily_store_sales"]["quality"]["checks"]["row_count"]


def test_a_changed_rule_is_written_into_the_pipeline_and_the_code_is_kept(project: Path):
    write_code(project, GOOD_CODE)
    module = project / "pipelines" / "daily_store_sales.py"
    code = module.read_text()
    _change_rule(project)
    intent, _, _ = load_intent(project, "daily_store_sales")
    assert refresh_pipeline(project, intent) == "pipelines/daily_store_sales.yaml"
    assert _row_count(project) == {"min": 3}
    assert module.read_text() == code
    assert refresh_pipeline(project, intent) is None  # already in step: nothing written


def test_refresh_does_not_write_a_pipeline_that_was_never_compiled(project: Path):
    intent, _, _ = load_intent(project, "daily_store_sales")
    assert refresh_pipeline(project, intent) is None
    assert not (project / "pipelines" / "daily_store_sales.yaml").exists()
