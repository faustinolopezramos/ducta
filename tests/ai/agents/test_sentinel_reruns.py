"""Sentinel re-runs started by the server, and the certificate of a re-run.

Regressions for the 2026-11-12 review of ducta.ai (Sentinel, child runs).

Each test failed on the code before the fix (see the review's reproduction scripts).
"""

from __future__ import annotations

import asyncio
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from ducta.ai.agents.runs import ducta_command
from ducta.ai.agents.sentinel import actions
from tests.ai.agents.sentinel_support import certs  # noqa: F401 — pytest fixtures, used by name


class TestServerReruns:
    def test_execute_off_the_event_loop_records_nothing(self, tmp_path):
        from ducta_server.execution.manager import ExecutionManager

        manager = ExecutionManager()
        with pytest.raises(RuntimeError):
            manager.execute(source_path=tmp_path, pipeline_name="p", env="dev")
        assert manager._store.list_all() == []
        assert manager._execution_queue.queue_depth == 0

    def test_execute_from_thread_without_a_running_manager_is_refused(self, tmp_path):
        from ducta_server.execution.manager import ExecutionManager

        manager = ExecutionManager()
        with pytest.raises(RuntimeError, match="not running"):
            manager.execute_from_thread(source_path=tmp_path, pipeline_name="p", env="dev")
        assert manager._store.list_all() == []

    def test_a_sentinel_rerun_from_a_worker_thread_runs_on_the_loop(self, tmp_path, monkeypatch):
        from ducta_server.execution.manager import ExecutionManager

        manager = ExecutionManager()
        seen: Dict[str, Any] = {}

        def fake_execute(**kwargs: Any) -> str:
            seen["loop"] = asyncio.get_running_loop()
            seen["thread"] = threading.current_thread()
            seen["kwargs"] = kwargs
            return "record"

        monkeypatch.setattr(manager, "execute", fake_execute)

        async def main() -> None:
            manager._loop = asyncio.get_running_loop()
            executor = actions.ServerExecutor(manager, "proj")
            # The way the hook, the periodic pass and Retry call it.
            await asyncio.to_thread(executor.rerun, tmp_path, "dev", "orders", ["clean"], True)
            assert seen["loop"] is manager._loop
            assert seen["thread"] is threading.main_thread()

        asyncio.run(main())
        assert seen["kwargs"]["user_id"] == "sentinel"
        assert seen["kwargs"]["node_names"] == ["clean"]


def test_a_project_module_does_not_shadow_the_standard_library(tmp_path):
    marker = tmp_path / "PLANTED"
    (tmp_path / "json.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    command = ducta_command("--help")
    assert command[1] == "-P"
    subprocess.run(command, cwd=tmp_path, capture_output=True, timeout=120)
    assert not marker.exists()


class TestCertificateOfTheRerun:
    START = datetime(2026, 11, 12, 10, 0, tzinfo=timezone.utc)
    END = datetime(2026, 11, 12, 10, 5, tzinfo=timezone.utc)

    def _at(self, minutes: float) -> str:
        return (self.START + timedelta(minutes=minutes)).isoformat()

    def test_a_later_run_by_a_person_is_not_taken(self, certs, tmp_path):
        certs += [
            ("dev", {"run_id": "sentinel", "pipeline": "p", "started_at": self._at(1)}),
            ("dev", {"run_id": "person", "pipeline": "p", "started_at": self._at(6)}),
            ("dev", {"run_id": "older", "pipeline": "p", "started_at": self._at(-10)}),
        ]
        found = actions._certificate_of_run(tmp_path, "dev", "p", self.START, self.END)
        assert found["run_id"] == "sentinel"

    def test_a_locked_rerun_takes_no_certificate(self, certs, tmp_path, monkeypatch):
        now = datetime.now(timezone.utc).isoformat()
        certs.append(("dev", {"run_id": "holder", "pipeline": "p", "started_at": now}))
        monkeypatch.setattr(
            "ducta.ai.agents.runs.run_pipeline",
            lambda *a, **k: SimpleNamespace(exit_code=7, output="locked", ok=False, locked=True),
        )
        event = actions.CliExecutor()._run(tmp_path, "dev", "p", [], False)
        assert event.run_id is None and event.status == "failed"
