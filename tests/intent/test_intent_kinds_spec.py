"""What streaming and ML intents may say.

Intents beyond batch (2026-11-26): streaming, ML features, and hybrid by composition.
"""

from __future__ import annotations

from typing import List

import pytest
import yaml

from ducta.ai.intent.spec import parse_intent
from tests.intent.intent_kinds_support import FEATURES_INTENT, STREAM_INTENT


def _parse(text: str, **changes: object) -> List[str]:
    data = yaml.safe_load(text)
    data.update(changes)
    return parse_intent("x", data)[1]


def test_a_streaming_intent_reads_its_stream_first_and_looks_up_the_rest():
    intent, problems = parse_intent("events_clean", yaml.safe_load(STREAM_INTENT))
    assert problems == [] and intent is not None
    assert intent.type == "streaming" and intent.is_stream
    assert intent.source == ("events", "raw.shop.events")
    assert intent.lookups == {"customers": "silver.crm.customers"}
    assert intent.output_mode == "append"


@pytest.mark.parametrize(
    "changes,needle",
    [
        ({"type": "hybrid"}, "a hybrid flow is two intents"),
        ({"type": "nope"}, "`type` is one of batch, streaming, ml"),
        ({"requires_dates": True}, "a streaming intent has no run window"),
        ({"stream": {"output_mode": "sometimes"}}, "stream.output_mode is one of"),
        ({"stream": {"checkpoint": "x"}}, "stream: unknown key(s) checkpoint"),
        ({"ml_stage": "training"}, "`ml_stage` is only for `type: ml`"),
    ],
)
def test_what_a_streaming_intent_may_not_say(changes, needle):
    assert any(needle in p for p in _parse(STREAM_INTENT, **changes)), _parse(
        STREAM_INTENT, **changes
    )


def test_a_streaming_example_takes_no_dates():
    data = yaml.safe_load(STREAM_INTENT)
    data["examples"][0]["start_date"] = "2026-11-20"
    assert any("take no start_date" in p for p in parse_intent("x", data)[1])


def test_an_ml_intent_compiles_features_only():
    assert _parse(FEATURES_INTENT) == []
    problems = _parse(FEATURES_INTENT, ml_stage="training")
    assert any("Training and evaluation depend on the model" in p for p in problems)
    assert any("`stream` is only for" in p for p in _parse(FEATURES_INTENT, stream={}))
