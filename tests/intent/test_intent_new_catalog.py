"""`ducta intent new` names the datasets missing from the catalog.

Found by running an intent end to end on the batch demo (2026-11-20):

- a changed rule was proved and locked while the pipeline kept the old one;
- a protected chain wrote its upstream pipelines, then stopped at a stale intent;
- ``intent new`` named datasets missing from the catalog without a word.
"""

from __future__ import annotations

from pathlib import Path


def test_intent_new_says_which_datasets_are_not_in_the_catalog(project: Path):
    from ducta.console.commands.intent_cmds import _not_in_catalog

    assert _not_in_catalog(project, ["raw_sales", "nope"], "gold.missing") == [
        "nope",
        "gold.missing",
    ]
    assert _not_in_catalog(project, ["source_dataset"], None) == []
