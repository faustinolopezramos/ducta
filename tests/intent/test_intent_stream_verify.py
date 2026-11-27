"""Proving a streaming intent through a micro-batch.

AI adoption review (2026-11-26): what a streaming intent promises, where its code goes,
how its proof fails, and the end of the old ``ai new`` drafts.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.intent.intent_kinds_support import (
    GOOD_STREAM,
    _stream_project,
    _write,
)


@pytest.mark.spark
def test_a_transform_that_returns_a_table_fails_its_example(stream_project_here):
    from ducta.ai.intent.verify import verify_project

    _write(stream_project_here, "events_clean", STATIC_RESULT)
    result = verify_project(stream_project_here, "events_clean")
    assert not result.ok
    problem = result.examples[0].problem
    assert "TypeError" in problem and "streaming DataFrame" in problem, problem


@pytest.mark.spark
def test_a_missing_lookup_fails_its_example_in_one_line(stream_project_here):
    from ducta.ai.intent.verify import verify_project

    _write(stream_project_here, "events_clean", MISSING_LOOKUP)
    result = verify_project(stream_project_here, "events_clean")
    problem = result.examples[0].problem
    assert problem.startswith("KeyError") and "\n" not in problem, problem


@pytest.mark.spark
def test_a_micro_batch_that_does_not_finish_is_not_compared(stream_project_here, monkeypatch):
    from pyspark.sql.streaming.query import StreamingQuery

    from ducta.ai.intent import verify

    monkeypatch.setattr(StreamingQuery, "awaitTermination", lambda self, timeout=None: False)
    _write(stream_project_here, "events_clean", GOOD_STREAM)
    result = verify.verify_project(stream_project_here, "events_clean")
    example = result.examples[0]
    assert not example.ok
    assert example.problem.startswith("TimeoutError: the micro-batch did not finish")
    assert example.missing == [] and example.unexpected == []


@pytest.mark.spark
def test_a_good_stream_is_proved_in_this_process(stream_project_here):
    from ducta.ai.intent.verify import verify_project

    _write(stream_project_here, "events_clean", GOOD_STREAM)
    result = verify_project(stream_project_here, "events_clean")
    assert result.ok, (result.static_errors, result.examples, result.sample_reason)


STATIC_RESULT = """\
def events_clean(df, params):
    return df.sparkSession.createDataFrame(
        [("e1", 5.0, "gold")], "event_id string, amount double, segment string"
    )
"""


MISSING_LOOKUP = """\
from ducta.stream import read_lookup


def events_clean(df, params):
    return df.join(read_lookup(df.sparkSession, params["nope"]), "customer_id")
"""


@pytest.fixture
def stream_project_here(tmp_path: Path, monkeypatch) -> Path:
    """The streaming project, as the working directory (verify imports its code).

    Verifying in this process puts the project on ``sys.path``; it is restored
    after the test, or a later project's ``src.<module>`` would resolve here.
    """
    import sys

    monkeypatch.setattr(sys, "path", list(sys.path))
    root = _stream_project(tmp_path)
    monkeypatch.chdir(root)
    return root
