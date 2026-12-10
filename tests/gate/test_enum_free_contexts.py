"""Dataset formats work as text or enum, and context dicts hold no enum."""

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


def test_a_query_dataset_is_recognised_whether_its_format_is_text_or_the_enum():
    assert InputLoader._is_query_format({"format": InputFormat.QUERY})
    assert InputLoader._is_query_format({"format": "query"})
    assert not InputLoader._is_query_format({"format": InputFormat.PARQUET})


def test_the_context_dicts_hold_no_enum(tmp_path):
    from ducta.setting.schemas import ConfigSchema

    schema = ConfigSchema(
        global_config={"mode": "local", "input_path": str(tmp_path), "output_path": str(tmp_path)},
        pipelines_config={"etl": {"type": "batch", "nodes": ["n"]}},
        nodes_config={"n": {"input": ["q"], "output": ["o"]}},
        input_config={"q": {"format": "query", "query": "SELECT 1 AS x"}},
        output_config={"o": {"format": "parquet", "filepath": str(tmp_path / "o")}},
    )

    def enums(value):
        if isinstance(value, Enum):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from enums(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                yield from enums(item)

    dicts = schema.to_dicts()
    assert list(enums(dicts)) == []
    assert dicts["input_config"]["q"]["format"] == "query"
    assert dicts["pipelines_config"]["etl"]["type"] == "batch"
