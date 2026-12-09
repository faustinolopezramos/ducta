"""setting/ + gate/ review of 2026-12-08.

- A ``format: query`` dataset never ran in a project: the Context held ``InputFormat.QUERY``
  and ``str()`` of it is ``'InputFormat.QUERY'``, so the node was skipped as "missing input".
- In-memory handoff served the frame a partial overwrite wrote as if it were the dataset,
  and a frame served from memory skipped the window, the partition filter and the
  fingerprint (the certificate did not list the input).
- Nested YAML aliases expanded exponentially: 441 bytes took 6 GB.
"""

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

# ── format: query ─────────────────────────────────────────────────────────────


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


# ── in-memory handoff ─────────────────────────────────────────────────────────


class _Context:
    def __init__(self) -> None:
        self.global_config = {"in_memory_handoff": True}


@pytest.fixture
def frame():
    return pd.DataFrame({"day": ["2026-01-01", "2026-01-02", "2026-01-03"], "v": [1, 2, 3]})


@pytest.mark.parametrize(
    "config",
    [
        {"partition": ["day"], "partition_overwrite": "dynamic"},
        {"format": "delta", "overwrite_strategy": "replaceWhere"},
        {"format": "delta", "replace_predicate": "day = '2026-01-02'"},
        {"options": {"replaceWhere": "day = '2026-01-02'"}},
        {"options": {"partitionOverwriteMode": "dynamic"}},
    ],
)
def test_a_partial_overwrite_is_not_passed_on(frame, config):
    # The dataset keeps what the overwrite did not replace: the frame is not all of it.
    context = _Context()
    handoff.offer(context, "/out/x", frame, "overwrite", config)
    assert handoff.take(context, "/out/x") is None


def test_a_partial_overwrite_drops_an_earlier_whole_frame(frame):
    context = _Context()
    handoff.offer(context, "/out/x", frame, "overwrite", {})
    handoff.offer(context, "/out/x", frame.head(1), "overwrite", {"partition_overwrite": "dynamic"})
    assert handoff.take(context, "/out/x") is None


def test_a_whole_overwrite_is_still_passed_on(frame):
    context = _Context()
    handoff.offer(context, "/out/x", frame, "overwrite", {"partition": ["day"]})
    assert handoff.take(context, "/out/x").equals(frame)


def test_a_frame_from_memory_gets_the_window_and_a_fingerprint(frame):
    context = {
        "global_config": {"in_memory_handoff": True, "mode": "local", "engine": "pandas"},
        "input_config": {
            "orders": {
                "format": "csv",
                "filepath": "s3://bucket/orders",
                "incremental": {"column": "day"},
            }
        },
    }
    handoff.offer(context, "s3://bucket/orders", frame, "overwrite")

    loaded = InputLoader(context).load_inputs(
        {"input": ["orders"]}, "node", "2026-01-02", "2026-01-02"
    )

    assert loaded[0]["day"].tolist() == ["2026-01-02"]
    # Read from memory or from disk, the input is on the run's record.
    assert "orders" in context["_input_fingerprints"]


# ── YAML aliases ──────────────────────────────────────────────────────────────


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
