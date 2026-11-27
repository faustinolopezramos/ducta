"""What a streaming intent's grain promises.

AI adoption review (2026-11-26): what a streaming intent promises, where its code goes,
how its proof fails, and the end of the old ``ai new`` drafts.
"""

from __future__ import annotations

import yaml

from ducta.ai.intent.render import pipeline_yaml
from ducta.ai.intent.spec import parse_intent
from tests.intent.intent_kinds_support import (
    STREAM_INTENT,
)

from .conftest import INTENT


def _intent(text: str, **changes: object):
    data = yaml.safe_load(text)
    data.update(changes)
    intent, problems = parse_intent("events_clean", data)
    assert intent is not None, problems
    return intent


def test_a_streaming_grain_says_it_holds_within_a_micro_batch():
    text = pipeline_yaml(_intent(STREAM_INTENT, grain=["event_id"]), "pipelines")
    assert "# grain [event_id] is checked per micro-batch" in text
    assert "rows repeated across batches are not caught" in text
    yaml.safe_load(text)  # still a valid pipeline file


def test_without_a_grain_a_stream_says_nothing_of_it():
    assert "micro-batch" not in pipeline_yaml(_intent(STREAM_INTENT), "pipelines")


def test_a_batch_grain_is_written_as_before():
    data = yaml.safe_load(INTENT)
    intent, problems = parse_intent("daily_store_sales", data)
    assert intent is not None and intent.grain, problems
    assert "micro-batch" not in pipeline_yaml(intent, "src")
