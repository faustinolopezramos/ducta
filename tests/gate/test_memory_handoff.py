"""Frames handed from memory to the next node: partial overwrites, window and fingerprint."""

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
