"""Regression: a `skip_downstream` quality-gate block used to report CLI exit 0.

`ExecutionCommands._execute_pipeline` only checked `_skipped_atomic_node`
(missing-dependency skips) after `run_pipeline_chain` returned — a gate block
under the default `skip_downstream` behavior lets that call return normally
(no exception), so the CLI reported a clean success even though a node was
blocked and its descendants skipped.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ducta.console.commands.execution_cmds import ExecutionCommands
from ducta.console.core import CLIConfig, ExitCode
from ducta.core.results import PipelineRunResult, RunStatus


class TestReuseUpstreamRerunAllConflict:
    """Regression: --reuse-upstream/--rerun-all are directly contradictory
    ("reuse what's materialized" vs "force everything to re-run") but both
    were silently threaded through with no validation — whichever won
    downstream did so with no indication the user's own flags disagreed."""

    def test_both_flags_set_is_rejected(self):
        cmd = ExecutionCommands()
        parsed_args = SimpleNamespace(reuse_upstream=True, rerun_all=True)

        result = cmd.handle_start(parsed_args)

        assert result == ExitCode.VALIDATION_ERROR.value

    def test_only_reuse_upstream_is_fine(self):
        cmd = ExecutionCommands()
        parsed_args = SimpleNamespace(reuse_upstream=True, rerun_all=False)
        # Past the conflict check it will fail later (missing config attrs,
        # no discoverable configuration, ...) — that's fine, we only care
        # that the conflict check itself didn't short-circuit it.
        try:
            result = cmd.handle_start(parsed_args)
        except Exception:  # noqa: BLE001 — only the exit code of a run that returns is checked
            return
        assert result != ExitCode.VALIDATION_ERROR.value


def _cmd_with_fake_executor(exec_obj):
    cmd = ExecutionCommands()
    cmd.config = CLIConfig(env="dev", pipeline="my_pipeline", node=None)
    cmd.config_manager = MagicMock()

    exec_obj.validate_pipeline.return_value = True
    exec_obj.list_pipelines.return_value = ["my_pipeline"]

    context_init = MagicMock()
    context_init.initialize.return_value = MagicMock()

    import ducta.core

    original = ducta.core.PipelineExecutor
    ducta.core.PipelineExecutor = MagicMock(return_value=exec_obj)
    try:
        return cmd._execute_pipeline(context_init)
    finally:
        ducta.core.PipelineExecutor = original


def _executor_returning(run_result: PipelineRunResult):
    """An executor whose chain run produces *run_result*.

    Everything the CLI reports now comes off the typed result, so the test no
    longer has to model which sub-executor a pipeline type happened to use, nor
    stub two levels of private attributes.
    """
    exec_obj = MagicMock()
    exec_obj.run_pipeline_chain.return_value = run_result
    return exec_obj


class TestGateBlockedReportsNonZeroExit:
    def test_gate_blocked_node_is_not_reported_as_success(self):
        exec_obj = _executor_returning(
            PipelineRunResult(
                pipeline="my_pipeline",
                status=RunStatus.GATE_BLOCKED,
                gate_blocked={
                    "risky_node": {
                        "status": "gate_blocked",
                        "error": "score 0.4 below threshold 0.8",
                    }
                },
            )
        )

        result = _cmd_with_fake_executor(exec_obj)

        assert result == ExitCode.EXECUTION_ERROR.value

    def test_hybrid_gate_block_is_not_reported_as_success(self):
        # A hybrid pipeline runs its batch phase through HybridExecutor's own
        # node_executor. The result carries gate blocks from whichever executor
        # ran, so the CLI no longer has to know which one that was.
        exec_obj = _executor_returning(
            PipelineRunResult(
                pipeline="my_pipeline",
                status=RunStatus.GATE_BLOCKED,
                gate_blocked={"hybrid_node": {"status": "gate_blocked", "error": "freshness gate"}},
            )
        )

        result = _cmd_with_fake_executor(exec_obj)

        assert result == ExitCode.EXECUTION_ERROR.value

    def test_clean_run_still_reports_success(self):
        exec_obj = _executor_returning(PipelineRunResult(pipeline="my_pipeline"))

        result = _cmd_with_fake_executor(exec_obj)

        assert result == ExitCode.SUCCESS.value

    def test_streaming_run_waits_for_its_queries_then_reports_success(self, monkeypatch):
        # The queries live in this process: the command stays until they end.
        from ducta.console import execution

        monkeypatch.setattr(execution, "_FOREGROUND_POLL_SECONDS", 0)
        exec_obj = _executor_returning(
            PipelineRunResult(
                pipeline="my_pipeline",
                status=RunStatus.RUNNING,
                streaming_execution_ids=["exec-1"],
            )
        )
        exec_obj.get_streaming_pipeline_status.side_effect = [
            {"active_queries": 1},
            {"active_queries": 0},
            {"active_queries": 0},
        ]

        result = _cmd_with_fake_executor(exec_obj)

        assert result == ExitCode.SUCCESS.value
        exec_obj.wait_for_streaming_startup.assert_called_once()
        assert exec_obj.get_streaming_pipeline_status.call_count == 3

    def test_a_hybrid_run_waits_for_its_stream_phase_before_reporting(self, monkeypatch):
        # The batch phase is over (status SUCCESS) but the stream phase runs in this
        # process: returning killed an `available_now` stream before its first batch.
        from ducta.console import execution

        monkeypatch.setattr(execution, "_FOREGROUND_POLL_SECONDS", 0)
        exec_obj = _executor_returning(
            PipelineRunResult(pipeline="my_pipeline", streaming_execution_ids=["exec-1"])
        )
        exec_obj.get_streaming_pipeline_status.side_effect = [
            {"active_queries": 1},
            {"active_queries": 1},
            {"active_queries": 0},
            {"active_queries": 0},
        ]

        result = _cmd_with_fake_executor(exec_obj)

        assert result == ExitCode.SUCCESS.value
        exec_obj.wait_for_streaming_startup.assert_called_once()
        assert exec_obj.get_streaming_pipeline_status.call_count == 4

    def test_a_lost_hybrid_stream_fails_the_run_even_when_the_batch_phase_passed(self, monkeypatch):
        from ducta.console import execution

        monkeypatch.setattr(execution, "_FOREGROUND_POLL_SECONDS", 0)
        monkeypatch.setattr(execution, "_FOREGROUND_MAX_UNANSWERED", 2)
        exec_obj = _executor_returning(
            PipelineRunResult(pipeline="my_pipeline", streaming_execution_ids=["exec-1"])
        )
        exec_obj.get_streaming_pipeline_status.return_value = {}

        assert _cmd_with_fake_executor(exec_obj) == ExitCode.EXECUTION_ERROR.value

    def test_missing_deps_skip_reports_a_dependency_error(self):
        # A skip used to exit 0, so no script wrapping `ducta` could tell a run
        # that did its work from one that skipped it. DEPENDENCY_ERROR names the
        # reason and stays distinct from a gate block's EXECUTION_ERROR.
        exec_obj = _executor_returning(
            PipelineRunResult(
                pipeline="my_pipeline",
                status=RunStatus.SKIPPED,
                skipped={"n1": "missing upstream input"},
            )
        )

        result = _cmd_with_fake_executor(exec_obj)

        assert result == ExitCode.DEPENDENCY_ERROR.value

    def test_a_gate_block_outranks_the_skips_it_caused(self):
        # A blocking gate cascades skips onto every descendant, so both
        # collections are populated. Only the gate names the cause; reporting
        # the consequence instead labelled a rejected-data run "missing
        # dependencies" and exited 5 rather than 4.
        exec_obj = _executor_returning(
            PipelineRunResult(
                pipeline="my_pipeline",
                status=RunStatus.GATE_BLOCKED,
                gate_blocked={"n2": {"error": "blocked"}},
                skipped={"n3": "skipped: upstream quality gate blocked at 'n2'"},
            )
        )

        assert _cmd_with_fake_executor(exec_obj) == ExitCode.EXECUTION_ERROR.value

    def test_reused_upstream_pipelines_are_reported(self):
        exec_obj = _executor_returning(
            PipelineRunResult(pipeline="my_pipeline", reused_pipelines=["raw", "clean"])
        )

        result = _cmd_with_fake_executor(exec_obj)

        assert result == ExitCode.SUCCESS.value


class TestSweepParallelCap:
    """Regression: --sweep-parallel had no ceiling and no relationship to
    available cores — requesting more workers than cores silently
    oversubscribed the machine instead of being capped with a warning."""

    def test_default_without_flag_is_unchanged(self):
        parsed_args = SimpleNamespace(sweep_parallel=None)
        assert ExecutionCommands._resolve_sweep_parallel(parsed_args) == 1

    def test_requested_within_core_count_is_unchanged(self, monkeypatch):
        monkeypatch.setattr("os.cpu_count", lambda: 8)
        parsed_args = SimpleNamespace(sweep_parallel=4)
        assert ExecutionCommands._resolve_sweep_parallel(parsed_args) == 4

    def test_requested_above_core_count_is_capped_with_warning(self, monkeypatch):
        monkeypatch.setattr("os.cpu_count", lambda: 4)
        parsed_args = SimpleNamespace(sweep_parallel=16)

        with patch("ducta.console.commands.execution_cmds.logger") as mock_logger:
            result = ExecutionCommands._resolve_sweep_parallel(parsed_args)
            mock_logger.warning.assert_called_once()

        assert result == 4

    def test_zero_or_negative_floors_at_one(self, monkeypatch):
        monkeypatch.setattr("os.cpu_count", lambda: 4)
        parsed_args = SimpleNamespace(sweep_parallel=0)
        assert ExecutionCommands._resolve_sweep_parallel(parsed_args) == 1


class TestWarnIfParallelSpark:
    def test_warns_when_context_has_spark(self):
        exec_obj = SimpleNamespace(context=SimpleNamespace(spark=MagicMock()))

        with patch("ducta.console.commands.execution_cmds.logger") as mock_logger:
            ExecutionCommands._warn_if_parallel_spark(exec_obj, 2)
            mock_logger.warning.assert_called_once()

    def test_no_warning_without_spark(self):
        exec_obj = SimpleNamespace(context=SimpleNamespace(spark=None))

        with patch("ducta.console.commands.execution_cmds.logger") as mock_logger:
            ExecutionCommands._warn_if_parallel_spark(exec_obj, 2)
            mock_logger.warning.assert_not_called()

    def test_no_warning_when_context_has_no_spark_attribute(self):
        exec_obj = SimpleNamespace(context=SimpleNamespace())

        with patch("ducta.console.commands.execution_cmds.logger") as mock_logger:
            ExecutionCommands._warn_if_parallel_spark(exec_obj, 2)
            mock_logger.warning.assert_not_called()


class TestMaxSweepSize:
    """Regression: --sweep and the API both called expand_sweep(spec) without
    max_runs=, so expand_sweep_grid truncated at its own internal default of
    50 during expansion — configuring max_sweep_size above 50 had no effect."""

    def test_parse_config_defaults_to_50(self):
        cmd = ExecutionCommands()
        parsed_args = SimpleNamespace(env="dev", pipeline="p", max_sweep_size=None)
        config = cmd._parse_config(parsed_args)
        assert config.max_sweep_size == 50

    def test_parse_config_honors_explicit_flag(self):
        cmd = ExecutionCommands()
        parsed_args = SimpleNamespace(env="dev", pipeline="p", max_sweep_size=200)
        config = cmd._parse_config(parsed_args)
        assert config.max_sweep_size == 200


class _RecordingPool:
    """A ProcessPoolExecutor stand-in that runs each submission inline and
    records it, so a test can tell "ran in a worker" from "ran in this process"."""

    submitted: list = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def submit(self, fn, payload):
        from concurrent.futures import Future

        _RecordingPool.submitted.append(payload)
        future: Future = Future()
        future.set_result(fn(payload))
        return future


class TestRunTrialsParallelSharedPrefix:
    """Trial 1 runs first, sequentially, into a shared prefix directory —
    only afterward do trials 2..N run in parallel, each given that directory
    as a read fallback (if trial 1 succeeded)."""

    def _cmd(self, tmp_path):
        cmd = ExecutionCommands()
        cmd.config = CLIConfig(env="dev", pipeline="p", sweep_parallel=2)
        exec_obj = SimpleNamespace(
            context=SimpleNamespace(
                global_config={"output_path": str(tmp_path)}, output_path=str(tmp_path)
            )
        )
        return cmd, exec_obj

    def test_single_trial_materializes_shared_prefix_in_a_worker(self, tmp_path, monkeypatch):
        # A single-trial sweep has no "rest" to parallelize: it returns right
        # after trial 1 — which still runs in a worker, never in this process.
        cmd, exec_obj = self._cmd(tmp_path)

        calls = []

        def fake_run_trial_in_process(payload):
            calls.append(dict(payload))
            return {
                "index": payload["trial_index"],
                "params": payload["params"],
                "metrics": {"val_f1": 0.9},
                "gate_blocked": [],
                "failed": False,
                "reason": None,
            }

        monkeypatch.setattr(
            "ducta.core.sweep_worker.run_trial_in_process", fake_run_trial_in_process
        )
        monkeypatch.setattr("concurrent.futures.ProcessPoolExecutor", _RecordingPool)
        _RecordingPool.submitted = []

        trials = [{"index": 1, "params": {"depth": 3}, "hyperparams": {"depth": 3}}]
        outcomes = cmd._run_trials_parallel(exec_obj, trials, "search-1", workers=2)

        assert [p["trial_index"] for p in _RecordingPool.submitted] == [1]
        assert len(calls) == 1
        from ducta.core.sweep_worker import shared_prefix_path

        assert calls[0]["output_path"] == shared_prefix_path(str(tmp_path), "search-1")
        assert outcomes == [
            {
                "index": 1,
                "params": {"depth": 3},
                "metrics": {"val_f1": 0.9},
                "gate_blocked": [],
                "failed": False,
                "reason": None,
            }
        ]

    def test_no_trial_runs_in_the_cli_process(self, tmp_path, monkeypatch):
        # Regression: trial 1 ran in this process, and a trial removes every
        # loguru sink — the CLI then logged nothing for the rest of the sweep.
        from loguru import logger

        cmd, exec_obj = self._cmd(tmp_path)
        calls = []

        def fake_run_trial_in_process(payload):
            calls.append(payload["trial_index"])
            return {
                "index": payload["trial_index"],
                "params": {},
                "metrics": {},
                "gate_blocked": [],
                "failed": False,
                "reason": None,
            }

        monkeypatch.setattr(
            "ducta.core.sweep_worker.run_trial_in_process", fake_run_trial_in_process
        )
        monkeypatch.setattr("concurrent.futures.ProcessPoolExecutor", _RecordingPool)
        _RecordingPool.submitted = []
        sink = logger.add(lambda _m: None)
        try:
            trials = [{"index": i, "params": {}, "hyperparams": {}} for i in range(1, 4)]
            outcomes = cmd._run_trials_parallel(exec_obj, trials, "search-1", workers=2)
            assert sink in logger._core.handlers  # type: ignore[attr-defined]
        finally:
            logger.remove(sink)

        submitted = [p["trial_index"] for p in _RecordingPool.submitted]
        assert submitted[0] == 1  # the shared prefix is built before the rest start
        assert sorted(submitted) == sorted(calls) == [1, 2, 3]
        assert [o["index"] for o in outcomes] == [1, 2, 3]

    def test_failed_trial_one_disables_fallback_for_the_rest(self, tmp_path, monkeypatch):
        cmd, exec_obj = self._cmd(tmp_path)

        seen_fallback_paths = []

        def fake_build_payloads(trials, *, read_fallback_paths=None, **kwargs):
            seen_fallback_paths.append(list(read_fallback_paths or []))
            return [
                {"trial_index": t["index"], "params": t.get("params") or {}, "output_path": None}
                for t in trials
            ]

        def fake_run_trial_in_process(payload):
            if payload["trial_index"] == 1:
                return {
                    "index": 1,
                    "params": {},
                    "metrics": {},
                    "gate_blocked": [],
                    "failed": True,
                    "reason": "boom",
                }
            return {
                "index": payload["trial_index"],
                "params": {},
                "metrics": {},
                "gate_blocked": [],
                "failed": False,
                "reason": None,
            }

        monkeypatch.setattr("ducta.core.sweep_worker.build_payloads", fake_build_payloads)
        monkeypatch.setattr(
            "ducta.core.sweep_worker.run_trial_in_process", fake_run_trial_in_process
        )

        class _FakeFuture:
            def __init__(self, value):
                self._value = value

            def result(self):
                return self._value

        class _FakePool:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def submit(self, fn, payload):
                return _FakeFuture(fn(payload))

        monkeypatch.setattr("concurrent.futures.ProcessPoolExecutor", _FakePool)
        monkeypatch.setattr("concurrent.futures.as_completed", lambda futures: list(futures.keys()))

        trials = [{"index": i, "params": {}, "hyperparams": {}} for i in range(1, 4)]
        outcomes = cmd._run_trials_parallel(exec_obj, trials, "search-1", workers=2)

        # Only the call for trials 2..3 goes through fake_build_payloads
        # (trial 1's payload is built via a direct single-trial call too —
        # both calls are recorded, the second must carry an empty fallback).
        assert seen_fallback_paths[-1] == []
        assert len(outcomes) == 3
        assert outcomes[0]["failed"] is True


class TestSweepRanking:
    """Which way a sweep ranks is decided before its first run, and never assumed: a
    search file without `objective` used to rank as "minimize", so a sweep ranked by
    val_auc named its worst run the best."""

    def _cmd(self, search_metric=None, objective=None):
        from ducta.mlrun.hyperparams import HyperparamConfig

        cmd = ExecutionCommands()
        cmd.config = CLIConfig(env="dev", pipeline="p", node=None, search_metric=search_metric)
        config = None
        if objective is not ...:
            data = {"algorithm": "grid", "search_space": {"d": [1, 2]}}
            if objective is not None:
                data["objective"] = objective
            config = HyperparamConfig.from_dict(data)
        cmd._resolve_hyperparams_config = lambda exec_obj: config
        return cmd

    def test_a_metric_without_a_direction_stops_the_sweep_before_it_runs(self):
        message = self._cmd(search_metric="val_auc")._sweep_ranking(None)
        assert isinstance(message, str)
        assert "nothing says whether a higher val_auc is better" in message

    def test_no_search_file_and_a_metric_stops_it_too(self):
        assert isinstance(
            self._cmd(search_metric="val_auc", objective=...)._sweep_ranking(None), str
        )

    def test_the_objective_gives_metric_and_direction(self):
        cmd = self._cmd(objective={"metric": "val_auc", "type": "maximize"})
        assert cmd._sweep_ranking(None) == ("val_auc", "maximize")

    def test_search_metric_overrides_the_metric_and_keeps_the_direction(self):
        cmd = self._cmd(search_metric="val_f1", objective={"metric": "val_auc", "type": "maximize"})
        assert cmd._sweep_ranking(None) == ("val_f1", "maximize")

    def test_no_metric_means_no_ranking_and_no_error(self):
        assert self._cmd()._sweep_ranking(None) == (None, None)

    def test_the_best_run_follows_the_direction(self):
        cmd = self._cmd()
        scored = [(1, {"d": 1}, {"val_auc": 0.893}), (2, {"d": 2}, {"val_auc": 0.889})]
        with patch("ducta.console.commands.execution_cmds.logger") as log:
            cmd._report_best_trial(scored, "val_auc", "maximize")
        assert "Best sweep run {}" in log.success.call_args[0][0]
        assert log.success.call_args[0][1] == 1


class TestOnlyAndNode:
    """`--only` and `--node` run the target alone; `--dry-run` shows the chain."""

    @staticmethod
    def _messages():
        from loguru import logger

        lines: list = []
        sink = logger.add(lambda m: lines.append(m.record["message"]), level="INFO")
        logger.enable("ducta")

        def stop():
            logger.disable("ducta")
            logger.remove(sink)

        return lines, stop

    def test_only_and_reuse_upstream_are_rejected_together(self):
        parsed_args = SimpleNamespace(only=True, reuse_upstream=True, rerun_all=False)

        assert ExecutionCommands().handle_start(parsed_args) == ExitCode.VALIDATION_ERROR.value

    def test_only_reaches_the_engine(self):
        exec_obj = _executor_returning(PipelineRunResult(pipeline="my_pipeline"))
        cmd = ExecutionCommands()
        cmd.config = CLIConfig(env="dev", pipeline="my_pipeline", only=True)
        cmd.config_manager = MagicMock()
        exec_obj.validate_pipeline.return_value = True
        with patch("ducta.core.PipelineExecutor", return_value=exec_obj):
            cmd._execute_pipeline(MagicMock())

        assert exec_obj.run_pipeline_chain.call_args.kwargs["only"] is True

    def test_dry_run_shows_the_chain_and_what_it_reuses(self):
        exec_obj = MagicMock()
        exec_obj.plan_pipeline_chain.return_value = [
            ("raw", "reuse"),
            ("gold", "run"),
            ("model", "run"),
        ]
        cmd = ExecutionCommands()
        cmd.config = CLIConfig(env="dev", pipeline="model", reuse_upstream=True)
        lines, stop = self._messages()
        try:
            cmd._report_dry_run_chain(exec_obj)
        finally:
            stop()

        assert "  Would run: gold → model" in lines
        assert "  Reused (up to date): raw" in lines

    def test_dry_run_with_only_says_the_pipelines_before_are_not_run(self):
        exec_obj = MagicMock()
        exec_obj.plan_pipeline_chain.return_value = [("model", "run")]
        cmd = ExecutionCommands()
        cmd.config = CLIConfig(env="dev", pipeline="model", only=True)
        lines, stop = self._messages()
        try:
            cmd._report_dry_run_chain(exec_obj)
        finally:
            stop()

        assert any("only (--only)" in line for line in lines)

    def test_a_skipped_node_says_who_writes_its_missing_input(self):
        context = SimpleNamespace(
            pipelines_config={
                "gold": {"nodes": ["aggregate"]},
                "model": {"nodes": ["features", "train"]},
            },
            nodes_config={
                "aggregate": {"input": ["raw.events"], "output": ["gold.summary"]},
                "features": {"input": ["gold.summary"], "output": ["ml.features"]},
                "train": {"input": ["ml.features"], "output": ["ml.model"]},
            },
        )
        cmd = ExecutionCommands()
        cmd.config = CLIConfig(env="dev", pipeline="model", node="train")
        lines, stop = self._messages()
        try:
            cmd._hint_missing_writers(
                context, {"train": "Node 'train' has missing input(s): ml.features"}
            )
        finally:
            stop()

        assert lines == [
            "'train' reads 'ml.features', written by node 'features' of pipeline 'model': "
            "run `ducta start -p model -n features` first, or drop --node train."
        ]
