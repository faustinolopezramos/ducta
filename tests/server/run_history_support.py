"""Helpers shared by the tests that came from one module: test_auth_off_sign_in.py, test_run_history_cli_runs.py, test_run_history_journal_status.py, test_run_history_orphans.py."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ducta_server.execution import cli_runs
from ducta_server.execution.manager import ExecutionManager
from ducta_server.models.execution import (
    ExecutionResponse,
    ExecutionStatus,
)

NOW = datetime.now(tz=timezone.utc)


def _record(execution_id: str, **overrides) -> ExecutionResponse:
    payload = {
        "id": execution_id,
        "pipeline_name": "silver.clean",
        "project_id": "batch",
        "env": "dev",
        "status": ExecutionStatus.SUCCESS,
        "started_at": NOW,
    }
    payload.update(overrides)
    return ExecutionResponse(**payload)


class _MemoryStore:
    def __init__(self, records=()):
        self._records = list(records)

    def list_all(self):
        return list(self._records)

    def contains(self, execution_id):
        return any(r.id == execution_id for r in self._records)


def _manager(memory, file_store) -> ExecutionManager:
    mgr = object.__new__(ExecutionManager)
    mgr._store = _MemoryStore(memory)
    mgr._file_log_store = file_store
    mgr._db_store = None
    return mgr


@pytest.fixture(autouse=True)
def _fresh_cache():
    cli_runs.clear_cache()
    yield
    cli_runs.clear_cache()
