"""YAML aliases: nested alias bombs are refused, ordinary anchors still work."""

from __future__ import annotations

import time
from enum import Enum
from pathlib import Path

import pandas as pd
import pytest

from ducta.gate import handoff
from ducta.gate.input import InputLoader
from ducta.setting.project import files
from ducta.setting.schemas import InputFormat


def _alias_bomb(levels: int) -> str:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x]"]
    for i in range(1, levels + 1):
        lines.append(f"a{i}: &a{i} [" + ", ".join([f"*a{i - 1}"] * 9) + "]")
    return "\n".join(lines) + "\n"


def test_nested_aliases_are_refused_before_they_expand():
    started = time.monotonic()
    with pytest.raises(ValueError, match="anchors and aliases expand to more than"):
        files.parse(Path("catalog/bomb.yaml"), _alias_bomb(7))
    assert time.monotonic() - started < 1


def test_the_position_index_does_not_walk_an_alias_twice():
    where: dict = {}
    files.index(Path("c.yaml"), _alias_bomb(3), (), where, "c.yaml")
    assert len(where) < 100  # 8,000+ entries when every alias was walked


def test_an_ordinary_anchor_still_works():
    text = "base: &b {format: parquet, options: {header: true}}\nchild:\n  <<: *b\n  format: csv\n"
    data = files.parse(Path("c.yaml"), text)
    assert data["child"] == {"format": "csv", "options": {"header": True}}
