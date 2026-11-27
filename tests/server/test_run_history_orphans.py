"""Runs whose process is gone are shown as interrupted.

UX review 2026-11-16: the history must agree with itself.

* Runs started from the CLI have a certificate and no server record: Runs and
  Certificates showed nothing while Health (reading certificates) showed them.
* A run a previous server left queued or running stayed "pending" forever.
* The stream page read "running" from the journal of a run that was over.
* With authentication off, the web app still asked for credentials.
"""

from __future__ import annotations

import asyncio
import json
import os

from ducta_server.execution.file_log_store import FileLogStore
from ducta_server.execution.manager_reads import as_interrupted_if_orphaned
from ducta_server.models.execution import (
    ExecutionStatus,
)
from tests.server.run_history_support import (
    _fresh_cache,  # noqa: F401 — pytest fixtures, used by name
    _manager,
    _record,
)


class TestOrphanedRuns:
    def test_unfinished_record_without_owner_is_interrupted(self):
        record = _record("x", status=ExecutionStatus.PENDING)

        settled = as_interrupted_if_orphaned(record, None)

        assert settled.status == ExecutionStatus.INTERRUPTED
        assert "server stopped" in (settled.error_message or "")

    def test_a_dead_owner_means_interrupted(self):
        record = _record("x", status=ExecutionStatus.RUNNING)
        owner = {"pid": 2**22 + 12345, "host": os.uname().nodename}

        assert as_interrupted_if_orphaned(record, owner).status == ExecutionStatus.INTERRUPTED

    def test_a_live_other_process_on_this_host_keeps_its_run(self):
        import socket

        record = _record("x", status=ExecutionStatus.RUNNING)
        owner = {"pid": os.getppid(), "host": socket.gethostname()}

        assert as_interrupted_if_orphaned(record, owner).status == ExecutionStatus.RUNNING

    def test_another_machine_is_left_alone(self):
        record = _record("x", status=ExecutionStatus.PENDING)

        settled = as_interrupted_if_orphaned(record, {"pid": 1, "host": "elsewhere.invalid"})

        assert settled.status == ExecutionStatus.PENDING

    def test_finished_records_are_untouched(self):
        record = _record("x", status=ExecutionStatus.FAILED, error_message="boom")

        assert as_interrupted_if_orphaned(record, None) is record

    def test_meta_records_its_owner(self, tmp_path):
        store = FileLogStore(str(tmp_path))
        store.start_run(_record("r", status=ExecutionStatus.PENDING))

        owner = store.read_owner("r")

        assert owner and owner["pid"] == os.getpid()

    def test_listing_shows_a_file_only_pending_run_as_interrupted(self, tmp_path):
        store = FileLogStore(str(tmp_path))
        store.finish_run(_record("old", status=ExecutionStatus.PENDING))
        # Written by a process that is gone.
        meta = tmp_path / "old" / "meta.json"
        data = json.loads(meta.read_text())
        data["owner"] = {"pid": 2**22 + 54321, "host": data["owner"]["host"]}
        meta.write_text(json.dumps(data))

        [run] = _manager([], store).list_executions()

        assert run.status == ExecutionStatus.INTERRUPTED

    def test_a_run_this_process_holds_is_never_interrupted(self, tmp_path):
        store = FileLogStore(str(tmp_path))
        live = _record("live", status=ExecutionStatus.RUNNING)
        store.start_run(live)

        [run] = _manager([live], store).list_executions()

        assert run.status == ExecutionStatus.RUNNING

    def test_startup_persists_the_interruption(self, tmp_path):
        store = FileLogStore(str(tmp_path))
        store.finish_run(_record("old", status=ExecutionStatus.RUNNING))
        meta = tmp_path / "old" / "meta.json"
        data = json.loads(meta.read_text())
        data.pop("owner")
        meta.write_text(json.dumps(data))
        mgr = _manager([], store)

        mgr._settle_orphaned_runs()

        assert json.loads(meta.read_text())["status"] == "interrupted"

    def test_opening_an_orphaned_run_by_id(self, tmp_path):
        store = FileLogStore(str(tmp_path))
        store.finish_run(_record("old", status=ExecutionStatus.PENDING))
        meta = tmp_path / "old" / "meta.json"
        data = json.loads(meta.read_text())
        data.pop("owner")
        meta.write_text(json.dumps(data))

        record = asyncio.run(_manager([], store)._load_persisted_record("old"))

        assert record is not None and record.status == ExecutionStatus.INTERRUPTED
