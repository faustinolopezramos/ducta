"""Review of core/, console/ and stream/ (2026-12-09): what each fix guarantees.

Every case here was proven wrong by a live run before the fix:

* a stream node's inline sink was locked by its *keys* ("format", "path");
* a stream stopped after one of its nodes gave up was certified ``success``, and
  SIGTERM on a stream exited 0;
* the CLI left a stream while a node waited to be restarted;
* a node cut off by its timeout or by Ctrl+C was missing from the certificate;
* a Python error in a node had no file or line without ``--verbose``;
* ``-q``/``-v`` were taken after ``start`` only;
* ``-e prdo`` ran the base project, writing under ``prdo/``.
"""

from __future__ import annotations

import textwrap
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

# ── run lock keys ──────────────────────────────────────────────────────────────


class TestStreamSinksAreLockedByWhatTheyWrite:
    def _keys(self, output: Any) -> List[str]:
        from ducta.core.run_lock import output_keys

        context = {"nodes_config": {"n": {"output": output}}}
        return output_keys(context, {"nodes": ["n"]}, node_name="n")

    def test_a_path_sink_is_locked_by_its_path(self):
        assert self._keys({"format": "parquet", "path": "data/dev/gold/x/"}) == ["data/dev/gold/x"]

    def test_a_topic_sink_is_locked_by_its_topic(self):
        assert self._keys({"format": "kafka", "options": {"topic": "orders"}}) == ["kafka:orders"]

    def test_a_sink_with_no_target_is_locked_by_its_node(self):
        assert self._keys({"format": "console"}) == ["stream.n"]

    def test_never_by_the_keys_of_its_spec(self):
        keys = self._keys({"format": "parquet", "path": "out"})
        assert "format" not in keys and "path" not in keys

    def test_dataset_outputs_are_unchanged(self):
        assert self._keys(["silver.a", "gold.b"]) == ["gold.b", "silver.a"]


# ── stream outcome ─────────────────────────────────────────────────────────────


class TestAStoppedStreamWithAFailedNodeIsNotASuccess:
    def _event(self, status: str, **nodes: str) -> Dict[str, Any]:
        return {
            "status": status,
            "nodes": {
                name: {"state": state, "error": f"{name} broke"} for name, state in nodes.items()
            },
        }

    def test_stopped_with_every_node_healthy_is_a_success(self):
        from ducta.core.executors.facade import _stream_succeeded

        assert _stream_succeeded(self._event("stopped", a="stopped", b="completed"))

    def test_stopped_after_a_node_gave_up_is_a_failure(self):
        from ducta.core.executors.facade import _stream_error, _stream_succeeded

        event = self._event("stopped", ingest="stopped", clean="failed")
        assert not _stream_succeeded(event)
        assert "node 'clean' failed: clean broke" in (_stream_error(event) or "")

    def test_an_error_status_is_a_failure(self):
        from ducta.core.executors.facade import _stream_succeeded

        assert not _stream_succeeded(self._event("error"))


class _FakeStreams:
    """What ``_stay_in_foreground`` asks of the executor, scripted."""

    def __init__(self, statuses: List[Dict[str, Any]], failed: Dict[str, str] = None):
        self.statuses = list(statuses)
        self.failed = failed or {}
        self.stopped = False
        self.waited_done = False

    def wait_for_streaming_startup(self, execution_id, timeout=None):
        return {"started": ["n"], "skipped": {}, "failed": {}}

    def get_streaming_pipeline_status(self, execution_id):
        if self.stopped or len(self.statuses) == 1:
            last = dict(self.statuses[-1])
            last["failed_nodes"] = self.failed
            return last
        return self.statuses.pop(0)

    def wait_for_streaming_done(self, execution_id, timeout=None):
        self.waited_done = True
        return True

    def stop_streaming_pipeline(self, execution_id, graceful=True):
        self.stopped = True
        return True


@pytest.fixture
def foreground(monkeypatch):
    from ducta.console import execution, stream_view

    monkeypatch.setattr(execution, "_FOREGROUND_POLL_SECONDS", 0)
    monkeypatch.setattr(stream_view, "render_start_summary", lambda *a, **k: "")
    monkeypatch.setattr(stream_view, "render_final_summary", lambda *a, **k: "")
    monkeypatch.setattr(
        stream_view, "LiveReporter", lambda *a, **k: SimpleNamespace(tick=lambda s: "")
    )
    return execution._stay_in_foreground


class TestTheCliWaitsForARestart:
    def test_no_active_query_but_a_restart_pending_is_not_the_end(self, foreground):
        streams = _FakeStreams(
            [
                {"status": "partial_failure", "active_queries": 0, "restart_pending": True},
                {"status": "partial_failure", "active_queries": 0, "restart_pending": True},
                {"status": "running", "active_queries": 1},
                {"status": "completed", "active_queries": 0},
            ]
        )
        assert foreground(streams, "p", "e1", "dev") == 0
        assert streams.statuses == [{"status": "completed", "active_queries": 0}]

    def test_it_waits_for_the_run_to_close_before_leaving(self, foreground):
        streams = _FakeStreams([{"status": "completed", "active_queries": 0}])
        foreground(streams, "p", "e1", "dev")
        assert streams.waited_done  # the certificate is sealed on close


class TestStoppingAStreamExitCodes:
    def _interrupted(self, foreground, interrupt, failed=None):
        streams = _FakeStreams([{"status": "running", "active_queries": 1}], failed)
        calls = []

        def get(execution_id):
            calls.append(execution_id)
            if len(calls) == 1:  # the start summary, before the waiting loop
                return {"status": "running", "active_queries": 1}
            if not streams.stopped:
                raise interrupt
            return {"status": "stopped", "active_queries": 0, "failed_nodes": failed or {}}

        streams.get_streaming_pipeline_status = get  # type: ignore[method-assign]
        return foreground(streams, "p", "e1", "dev")

    def test_ctrl_c_is_a_clean_stop(self, foreground):
        assert self._interrupted(foreground, KeyboardInterrupt()) == 0

    def test_sigterm_exits_143(self, foreground):
        from ducta.console.cli import EXIT_SIGTERM, TerminationRequested

        assert self._interrupted(foreground, TerminationRequested()) == EXIT_SIGTERM == 143

    def test_a_node_that_had_failed_fails_the_stop(self, foreground):
        from ducta.console.cli import TerminationRequested

        code = self._interrupted(
            foreground, TerminationRequested(), failed={"clean": "gave up after 3 restart(s)"}
        )
        assert code == 4


# ── certificate ────────────────────────────────────────────────────────────────


class TestOneCertificateEntryPerNode:
    def test_the_first_record_of_a_node_is_kept(self):
        from ducta.core.ledger import RunLedger

        ledger = RunLedger(SimpleNamespace())
        ledger.record_node(name="extract", status="failed", error="timeout exceeded (2s)")
        ledger.record_node(name="extract", status="failed", error="was cancelled")
        ledger.record_node(name="load", status="success")

        names = [(r["name"], r["error"]) for r in ledger.node_details]
        assert names == [("extract", "timeout exceeded (2s)"), ("load", None)]


class TestAnInterruptedNodeIsInTheCertificate:
    def test_hard_cancel_records_the_node_and_a_gap(self, monkeypatch):
        from ducta.core.execution import coordinator as module
        from ducta.core.execution.coordinator import ParallelCoordinator
        from ducta.core.ledger import RunLedger

        monkeypatch.setattr(module, "cancel_node", lambda context, node: None)
        context = SimpleNamespace(nodes_config={"extract": {"output": ["bronze.x"]}})
        ledger = RunLedger(context)
        coordinator = ParallelCoordinator.__new__(ParallelCoordinator)
        coordinator.context = context
        coordinator._ledger = ledger
        future = SimpleNamespace(cancel=lambda: False)

        coordinator.cancel_all([(future, {"node_name": "extract", "start_time": 0.0})], hard=True)

        assert [(r["name"], r["status"]) for r in ledger.node_details] == [("extract", "failed")]
        assert not ledger.evidence_complete


# ── error location ─────────────────────────────────────────────────────────────


class TestAUserErrorShowsWhereItHappened:
    def test_the_users_file_and_line_without_verbose(self, tmp_path, monkeypatch):
        from ducta.console.ux.error_analyzer import classify_error

        module = tmp_path / "pipelines" / "etl.py"
        module.parent.mkdir()
        module.write_text(
            textwrap.dedent(
                """
                def transform(df):
                    row = {}
                    return row["boom_column"]
                """
            )
        )
        monkeypatch.chdir(tmp_path)
        namespace: Dict[str, Any] = {}
        exec(compile(module.read_text(), str(module), "exec"), namespace)
        try:
            namespace["transform"](None)
        except KeyError as error:
            analysis = classify_error(str(error), error)

        assert analysis["python_location"] == {"file": "pipelines/etl.py", "line": "4"}


# ── CLI arguments ──────────────────────────────────────────────────────────────


class TestVerbosityAfterAnyCommand:
    @pytest.mark.parametrize(
        "argv",
        [
            ["check", "-e", "dev", "-q"],
            ["list", "-v"],
            ["config", "show", "-e", "dev", "-q"],
            ["certify", "list", "-v"],
            ["model", "list", "-q"],
        ],
    )
    def test_accepted(self, argv):
        from ducta.console.parser import UnifiedArgumentParser

        parsed = UnifiedArgumentParser.create().parse_args(argv)
        assert getattr(parsed, "quiet", False) or getattr(parsed, "verbose", False)

    def test_before_the_command_is_not_overwritten(self):
        from ducta.console.parser import UnifiedArgumentParser

        parsed = UnifiedArgumentParser.create().parse_args(["-q", "check"])
        assert parsed.quiet


class TestAMistypedEnvironment:
    @pytest.fixture
    def project(self, tmp_path):
        from ducta.console.templates import TemplateGenerator, TemplateType

        TemplateGenerator(tmp_path).generate_project(TemplateType.MEDALLION_BASIC, "p")
        return tmp_path

    def test_a_typo_of_a_declared_one_is_refused(self, project):
        from ducta.setting.project.loader import load_project_v2
        from ducta.setting.project.overlay import EnvironmentTypoError

        with pytest.raises(EnvironmentTypoError) as caught:
            load_project_v2(project, "prdo")
        assert caught.value.suggestion == "prod"
        assert caught.value.exit_code == 3

    @pytest.mark.parametrize("env", ["base", "ci", "sandbox_ana", "dev", "PROD"])
    def test_other_names_still_load(self, project, env):
        from ducta.setting.project.loader import load_project_v2

        assert load_project_v2(project, env) is not None

    def test_the_cli_exits_3(self, project, monkeypatch):
        from ducta.console.cli import UnifiedCLI

        monkeypatch.chdir(project)
        assert UnifiedCLI().run(["check", "-e", "prdo"]) == 3
