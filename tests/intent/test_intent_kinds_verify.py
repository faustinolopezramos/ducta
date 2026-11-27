"""Proving streaming and ML intents on real data.

Intents beyond batch (2026-11-26): streaming, ML features, and hybrid by composition.
"""

from __future__ import annotations

import pytest

from tests.intent.intent_kinds_support import (
    AGGREGATING_STREAM,
    GOOD_FEATURES,
    GOOD_STREAM,
    _write,
    stream_project,  # noqa: F401 — pytest fixtures, used by name
)


@pytest.mark.spark
def test_a_stream_is_proved_through_a_real_micro_batch(stream_project):
    from ducta.ai.intent.verify import run_verify

    _write(stream_project, "events_clean", GOOD_STREAM)
    result = run_verify(stream_project, "events_clean")
    assert result.static_errors == [] and result.type_problems == []
    assert [e.ok for e in result.examples] == [True], result.examples
    assert result.sample_status == "checked", result.sample_reason
    assert result.sample_rows_in == {"raw.shop.events": 2, "silver.crm.customers": 2}
    assert result.sample_rows_out == 1
    assert result.ok


@pytest.mark.spark
def test_what_a_streaming_query_refuses_fails_the_example(stream_project):
    from ducta.ai.intent.verify import run_verify

    _write(stream_project, "events_clean", AGGREGATING_STREAM)
    result = run_verify(stream_project, "events_clean")
    assert not result.ok
    (example,) = result.examples
    assert "AnalysisException" in example.problem and "watermark" in example.problem


@pytest.mark.spark
def test_ml_features_are_proved_like_a_batch_node(stream_project):
    from ducta.ai.intent.verify import run_verify

    _write(stream_project, "store_features", GOOD_FEATURES)
    result = run_verify(stream_project, "store_features")
    assert [e.ok for e in result.examples] == [True], result.examples
    assert result.sample_status == "checked", result.sample_reason
    assert result.ok, (result.static_errors, result.type_problems, result.rule_errors)
