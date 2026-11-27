"""Stream quality keeps its baseline and its history.

Regressions for the 2026-11-12 review of ducta.stream (no Spark needed).

The micro-batch writes are tested on a real session in
tests/integration/test_streaming_review_2026_11_12_live.py.
"""

from __future__ import annotations

from typing import Any, List

import pytest

from ducta.stream.micro_batch import _BufferedStorage


class _Storage:
    def __init__(self, fmt: str) -> None:
        self.format = fmt
        self.calls: List[str] = []

    def save_baseline(self, *a: Any) -> None:
        self.calls.append("save_baseline")

    def append_history(self, *a: Any) -> None:
        self.calls.append("append_history")

    def save_report(self, *a: Any) -> None:
        self.calls.append("save_report")


def test_the_baseline_is_never_held_back():
    inner = _Storage("parquet")
    buffered = _BufferedStorage(inner)
    buffered.save_baseline({}, "d")
    buffered.save_report({}, "r", "d")
    assert inner.calls == ["save_baseline"]  # the report waits for the verdict


@pytest.mark.parametrize("fmt, at_once", [("json", True), ("parquet", False), ("delta", False)])
def test_a_local_json_history_is_written_every_batch(fmt, at_once):
    inner = _Storage(fmt)
    _BufferedStorage(inner).append_history("d", {"row_count": 1})
    assert (inner.calls == ["append_history"]) is at_once
