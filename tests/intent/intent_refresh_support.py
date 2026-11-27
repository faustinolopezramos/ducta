"""Helpers shared by the tests that came from one module: test_intent_chain_guard.py, test_intent_new_catalog.py, test_intent_refresh.py."""

from __future__ import annotations

from pathlib import Path


def _change_rule(project: Path) -> None:
    path = project / "intents" / "daily_store_sales.intent.yaml"
    path.write_text(path.read_text().replace("row_count: {min: 1}", "row_count: {min: 3}"))
