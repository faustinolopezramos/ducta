"""A retry repeats the run it retries.

``ExecutionManager.retry`` passed on only the pipeline, environment, node and
dry-run flag. Everything else was dropped, so retrying a *sample* run started a
full run that wrote the real datasets, and a run over some nodes, dates or
hyperparameters came back as a different run. The record now keeps what the
run was asked for, and the retry hands all of it back.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from ducta_server.execution.manager import ExecutionManager
from ducta_server.models.execution import ExecutionResponse, ExecutionStatus

_ASKED = dict(
    node_names=["clean", "aggregate"],
    sample_rows=50,
    start_date="2026-01-01",
    end_date="2026-01-31",
    model_version="3",
    hyperparams={"max_depth": 4},
    sanity_only=True,
    reuse_upstream=True,
    rerun_all=True,
)


def _run_and_retry(tmp_path: Path, monkeypatch, **asked):
    specs = []

    async def capture(self, execution_id, spec):
        specs.append(spec)

    monkeypatch.setattr(ExecutionManager, "_run_execution", capture)

    async def scenario():
        manager = ExecutionManager()
        first = manager.execute(source_path=tmp_path, pipeline_name="etl", env="dev", **asked)
        await asyncio.sleep(0)
        manager._store.get(first.id).status = ExecutionStatus.FAILED
        second = manager.retry(first.id, source_path=tmp_path)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return first, second

    first, second = asyncio.run(scenario())
    return first, second, specs


def test_a_retried_sample_run_stays_a_sample_run(tmp_path, monkeypatch):
    _, _, specs = _run_and_retry(tmp_path, monkeypatch, sample_rows=50)
    original, retried = specs
    assert original.sample_rows == retried.sample_rows == 50


def test_a_retry_repeats_everything_the_run_was_asked_for(tmp_path, monkeypatch):
    first, second, specs = _run_and_retry(tmp_path, monkeypatch, **_ASKED)
    original, retried = specs
    for name, value in _ASKED.items():
        assert getattr(retried, name) == getattr(original, name) == value, name
    # And the new record says so too, so a retry of the retry is the same run again.
    for name, value in _ASKED.items():
        assert getattr(second, name) == value, name
    assert second.id != first.id


def test_a_retry_is_not_a_debug_session(tmp_path, monkeypatch):
    _, _, specs = _run_and_retry(tmp_path, monkeypatch, pause_after=["clean"])
    assert specs[1].pause_after is None
    assert specs[1].debug is False


def test_a_record_written_before_these_fields_existed_still_loads():
    old = {
        "id": "r1",
        "pipeline_name": "etl",
        "env": "dev",
        "status": "success",
        "sample_rows": 10,
    }
    record = ExecutionResponse.model_validate(old)
    assert record.sample_rows == 10
    assert record.start_date is None and record.hyperparams is None
    assert record.sanity_only is False and record.rerun_all is False
