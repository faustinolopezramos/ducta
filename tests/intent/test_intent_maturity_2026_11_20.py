"""
Found by running an intent end to end on the batch demo (2026-11-20):

- a changed rule was proved and locked while the pipeline kept the old one;
- a protected chain wrote its upstream pipelines, then stopped at a stale intent;
- ``intent new`` named datasets missing from the catalog without a word.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ducta.ai.intent.guard import refuse_stale_chain
from ducta.ai.intent.render import refresh_pipeline
from ducta.ai.intent.spec import load_intent

from .conftest import GOOD_CODE, write_code
from .test_intent_core import _lock


def _context(project: Path) -> SimpleNamespace:
    return SimpleNamespace(_config_file_path=str(project / "ducta.yaml"))


def _change_rule(project: Path) -> None:
    path = project / "intents" / "daily_store_sales.intent.yaml"
    path.write_text(path.read_text().replace("row_count: {min: 1}", "row_count: {min: 3}"))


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


def test_a_protected_chain_with_a_stale_intent_is_refused_before_its_first_step(project: Path):
    from ducta.core.errors import ConfigurationError

    write_code(project, GOOD_CODE)
    _lock(project)
    refuse_stale_chain(_context(project), ["etl", "daily_store_sales"], "prod")  # in sync
    _change_rule(project)
    with pytest.raises(ConfigurationError) as raised:
        refuse_stale_chain(_context(project), ["etl", "daily_store_sales"], "prod")
    assert "Nothing in the chain ran" in raised.value.message
    # Elsewhere the step's own check warns when it runs: nothing to refuse here.
    refuse_stale_chain(_context(project), ["etl", "daily_store_sales"], "dev")


def test_a_chain_without_compiled_intents_is_left_alone(project: Path):
    refuse_stale_chain(_context(project), ["etl"], "prod")


def test_intent_new_says_which_datasets_are_not_in_the_catalog(project: Path):
    from ducta.console.commands.intent_cmds import _not_in_catalog

    assert _not_in_catalog(project, ["raw_sales", "nope"], "gold.missing") == [
        "nope",
        "gold.missing",
    ]
    assert _not_in_catalog(project, ["source_dataset"], None) == []
