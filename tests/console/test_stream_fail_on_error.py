"""A stream node that failed for good ends the run when fail_on_error is on.

UX/DX review 2026-12-17: with `clean_events` broken, `ingest_events` kept writing
bronze and the process waited for a Ctrl+C that, under a scheduler or in a
container, never comes. Exit 4 came only after it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ducta.console import execution
from ducta.console.core import ExitCode


class _Executor:
    def __init__(self, fail_on_error):
        gs = {} if fail_on_error is None else {"fail_on_error": fail_on_error}
        self.context = SimpleNamespace(global_config=gs)
        self.stopped = []
        self.polls = 0

    def wait_for_streaming_startup(self, execution_id, timeout):
        return {}

    def get_streaming_pipeline_status(self, execution_id):
        self.polls += 1
        if self.stopped or self.polls > 3:
            return {"active_queries": 0, "status": "stopped"}
        return {"active_queries": 1, "failed_nodes": {"clean": "column `amout` not found"}}

    def stop_streaming_pipeline(self, execution_id, graceful=True):
        self.stopped.append(execution_id)
        return True

    def wait_for_streaming_done(self, execution_id, timeout):
        return True


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(execution.time, "sleep", lambda s: None)


@pytest.mark.parametrize("setting", [True, None])
def test_a_failed_node_stops_the_stream_and_exits_4(setting):
    executor = _Executor(setting)

    code = execution._stay_in_foreground(executor, "events", "e1")

    assert code == ExitCode.EXECUTION_ERROR.value
    assert executor.stopped == ["e1"]


def test_fail_on_error_false_keeps_the_other_nodes_running():
    executor = _Executor(False)

    execution._stay_in_foreground(executor, "events", "e1")

    assert executor.stopped == []
    assert executor.polls > 3
