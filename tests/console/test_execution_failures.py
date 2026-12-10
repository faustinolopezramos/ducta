"""``ducta start`` when something is wrong: the exit code and what the user is told.

The happy paths are in test_execution_cmds.py; these are the refusals and failures of
``--sanity-only``, ``--dry-run``, a run that raises, a sweep and a search, on a fake
executor (no Spark).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import List
from unittest.mock import MagicMock

import pytest
from loguru import logger

import ducta.core
from ducta.console.commands.execution_cmds import ExecutionCommands
from ducta.console.core import CLIConfig, ExitCode
from ducta.core.results import PipelineRunResult


@pytest.fixture
def logs():
    messages: List[str] = []
    logger.enable("ducta")  # a library: Ducta's logging is off until a CLI turns it on
    sink = logger.add(lambda m: messages.append(m.record["message"]), level="DEBUG")
    yield messages
    logger.remove(sink)
    logger.disable("ducta")


def _cmd(**config) -> ExecutionCommands:
    cmd = ExecutionCommands()
    cmd.config = CLIConfig(env="dev", pipeline=config.pop("pipeline", "p"), **config)
    cmd.config_manager = MagicMock(project_root=None)
    return cmd


def _init(context) -> MagicMock:
    context_init = MagicMock()
    context_init.initialize.return_value = context
    return context_init


@pytest.fixture
def executor(monkeypatch):
    """The ``PipelineExecutor`` the commands build, as a mock the test configures."""
    exec_obj = MagicMock()
    exec_obj.validate_pipeline.return_value = True
    exec_obj.list_pipelines.return_value = ["p"]
    exec_obj.get_pipeline_info.return_value = {"nodes": ["a", "b"]}
    exec_obj.context = SimpleNamespace(
        nodes_config={"a": {}, "b": {}}, pipelines_config={"p": {}}, global_config={}
    )
    monkeypatch.setattr(ducta.core, "PipelineExecutor", MagicMock(return_value=exec_obj))
    return exec_obj


class TestSanityOnly:
    def test_an_unknown_pipeline_is_a_validation_error(self, logs):
        context = SimpleNamespace(pipelines={})
        code = _cmd(pipeline="nope")._handle_sanity_only(_init(context))
        assert code == ExitCode.VALIDATION_ERROR.value
        assert "Pipeline 'nope' not found" in logs

    def test_a_failing_check_is_a_validation_error(self, monkeypatch, logs):
        context = SimpleNamespace(pipelines={"p": {"nodes": ["a"]}}, nodes_config={"a": {}})
        failed = {"a": SimpleNamespace(passed=False), "b": SimpleNamespace(passed=True)}
        monkeypatch.setattr(
            "ducta.check.engine.SanityPhaseRunner.run_preflight_checks",
            lambda self, *a, **k: failed,
        )
        monkeypatch.setattr(
            "ducta.check.engine.QualityReporter.render_pipeline_summary", lambda *a, **k: None
        )
        assert _cmd()._handle_sanity_only(_init(context)) == ExitCode.VALIDATION_ERROR.value
        assert "1 node(s) failed sanity checks" in logs

    def test_passing_checks_succeed(self, monkeypatch):
        context = SimpleNamespace(pipelines={"p": {"nodes": ["a"]}}, nodes_config={"a": {}})
        monkeypatch.setattr(
            "ducta.check.engine.SanityPhaseRunner.run_preflight_checks",
            lambda self, *a, **k: {"a": SimpleNamespace(passed=True)},
        )
        monkeypatch.setattr(
            "ducta.check.engine.QualityReporter.render_pipeline_summary", lambda *a, **k: None
        )
        assert _cmd()._handle_sanity_only(_init(context)) == ExitCode.SUCCESS.value

    def test_a_crash_in_the_checks_is_a_general_error_not_a_traceback(self, logs):
        class Broken:
            @property
            def pipelines(self):
                raise RuntimeError("config exploded")

        assert _cmd()._handle_sanity_only(_init(Broken())) == ExitCode.GENERAL_ERROR.value
        assert "Sanity check error: config exploded" in logs


class TestDryRun:
    def test_an_unknown_pipeline_lists_the_known_ones(self, executor, logs):
        executor.validate_pipeline.return_value = False
        code = _cmd()._handle_dry_run(_init(object()))
        assert code == ExitCode.VALIDATION_ERROR.value
        assert "Available: p" in logs

    def test_a_project_without_pipelines_says_so(self, executor, logs):
        executor.validate_pipeline.return_value = False
        executor.list_pipelines.return_value = []
        _cmd()._handle_dry_run(_init(object()))
        assert "No pipelines are defined in this configuration" in logs

    def test_a_misspelt_node_is_refused_with_a_suggestion(self, executor, logs):
        code = _cmd(node="aa")._handle_dry_run(_init(object()))
        assert code == ExitCode.VALIDATION_ERROR.value
        assert "Node 'aa' does not exist. Did you mean 'a'?" in logs

    def test_a_node_of_another_pipeline_only_warns(self, executor, logs):
        executor.context.nodes_config["other"] = {}
        assert _cmd(node="other")._handle_dry_run(_init(object())) == ExitCode.SUCCESS.value
        assert "Node 'other' is not part of pipeline 'p'" in logs

    def test_it_reports_what_would_run(self, executor, logs):
        cmd = _cmd(node="a", start_date="2026-01-01", end_date="2026-01-31")
        assert cmd._handle_dry_run(_init(object())) == ExitCode.SUCCESS.value
        assert "  Nodes: a, b" in logs
        assert "  Start date: 2026-01-01" in logs

    def test_a_crash_while_reporting_is_a_general_error(self, executor, logs):
        executor.get_pipeline_info.side_effect = [{"nodes": []}, RuntimeError("boom")]
        cmd = _cmd(node="a")
        assert cmd._handle_dry_run(_init(object())) == ExitCode.GENERAL_ERROR.value
        assert "Dry-run error: boom" in logs


class TestExecute:
    def test_invalid_hyperparams_json_is_refused_before_running(self, executor, logs):
        code = _cmd(hyperparams="{not json")._execute_pipeline(_init(object()))
        assert code == ExitCode.VALIDATION_ERROR.value
        executor.run_pipeline_chain.assert_not_called()

    def test_an_unknown_pipeline_is_refused(self, executor):
        executor.validate_pipeline.return_value = False
        code = _cmd()._execute_pipeline(_init(object()))
        assert code == ExitCode.VALIDATION_ERROR.value


class TestRunFailure:
    def test_a_failure_outside_any_node_is_said_plainly_with_its_exit_code(self, monkeypatch):
        said = []
        monkeypatch.setattr(
            "ducta.console.cli._report_error", lambda message, hints: said.append((message, hints))
        )
        monkeypatch.setattr("ducta.console.ux.view.nodes_seen", lambda: ([], []))
        error = RuntimeError("the run lock is held")
        error.exit_code = 7
        error.hints = [("ducta status", "see who holds it")]

        assert _cmd()._report_run_failure(error, ["a"]) == 7
        assert said == [("the run lock is held", [("ducta status", "see who holds it")])]

    def test_a_node_failure_gets_the_run_failure_block(self, monkeypatch, tmp_path):
        shown = {}
        monkeypatch.setattr(
            "ducta.console.ux.view.print_run_failure", lambda error, **kw: shown.update(kw)
        )
        error = RuntimeError("node a failed")
        error.failed_nodes = ["a"]
        cmd = _cmd()
        cmd.config_manager = MagicMock(project_root=tmp_path)

        assert cmd._report_run_failure(error, ["a", "b"]) == ExitCode.EXECUTION_ERROR.value
        assert shown["log_file"] == str(tmp_path / "logs" / "ducta.log")
        assert shown["all_nodes"] == ["a", "b"]


class TestSweep:
    def test_a_missing_sweep_file_is_a_validation_error(self, executor, tmp_path, logs):
        code = _cmd()._execute_sweep(executor, None, str(tmp_path / "nope.yaml"))
        assert code == ExitCode.VALIDATION_ERROR.value
        assert any(m.startswith("Invalid sweep spec: Sweep spec not found") for m in logs)

    def test_a_failed_and_a_blocked_run_fail_the_sweep(self, executor, tmp_path, logs):
        spec = tmp_path / "sweep.yaml"
        spec.write_text("lr: [0.1, 0.2, 0.3]\n")
        executor.run_pipeline.side_effect = [
            PipelineRunResult(pipeline="p", metrics={"auc": 0.7}),
            PipelineRunResult(pipeline="p", gate_blocked={"a": "rows"}),
            RuntimeError("oom"),
        ]
        cmd = _cmd(sweep_reuse_upstream=False)

        assert cmd._execute_sweep(executor, None, str(spec)) == ExitCode.EXECUTION_ERROR.value
        assert "Sweep run 2/3 was blocked by a quality gate: a" in logs
        assert "Sweep run 3/3 failed: oom" in logs
        assert "Sweep completed with 2 failed run(s)" in logs

    def test_a_ranked_sweep_names_its_best_run(self, executor, tmp_path, logs):
        spec = tmp_path / "sweep.yaml"
        spec.write_text("lr: [0.1, 0.2]\n")
        executor.run_pipeline.side_effect = [
            PipelineRunResult(pipeline="p", metrics={"val_auc": 0.7}),
            PipelineRunResult(pipeline="p", metrics={"val_auc": 0.9}),
        ]
        hp = SimpleNamespace(objective={"metric": "auc"}, direction="maximize")
        executor.context.get_pipeline_ml_info = lambda _p: {"hyperparams_config": hp}
        cmd = _cmd(sweep_reuse_upstream=False)

        assert cmd._execute_sweep(executor, None, str(spec)) == ExitCode.SUCCESS.value
        assert any(m.startswith("Best sweep run 2: val_auc=0.900000") for m in logs)

    def test_a_ranked_sweep_where_no_run_logged_the_metric(self, logs):
        _cmd()._report_best_trial([(1, {"lr": 0.1}, {"loss": 1.0})], "auc", "maximize")
        assert "No sweep run logged 'auc' (or val_auc): nothing to rank" in logs

    def test_with_the_chain_reuse_trial_two_reuses_what_trial_one_built(self, executor):
        cmd = _cmd(sweep_reuse_upstream=True)
        cmd._run_trial(executor, {"lr": 0.1}, trial_index=1)
        cmd._run_trial(executor, {"lr": 0.2}, trial_index=2)
        reuse = [c.kwargs["reuse_upstream"] for c in executor.run_pipeline_chain.call_args_list]
        assert reuse == [False, True]


class TestSearch:
    def test_search_without_a_hyperparams_config_is_refused(self, executor, logs):
        assert _cmd(search=True)._execute_search(executor, None) == ExitCode.VALIDATION_ERROR.value
        assert any(m.startswith("--search needs a hyperparams_config") for m in logs)


class TestResolvers:
    def test_the_seed_comes_from_global_config(self, executor):
        executor.context.global_config = {"random_seed": "42"}
        assert _cmd()._resolve_seed(executor) == 42

    def test_an_unreadable_seed_is_no_seed(self, executor):
        executor.context.global_config = {"random_seed": "not a number"}
        assert _cmd()._resolve_seed(executor) is None

    def test_a_context_that_cannot_answer_gives_no_hyperparams_config(self, executor):
        def broken(_pipeline):
            raise KeyError("p")

        executor.context.get_pipeline_ml_info = broken
        assert _cmd()._resolve_hyperparams_config(executor) is None

    @pytest.mark.parametrize(
        "split, expected",
        [
            (None, "without a declarative split"),
            ({"test_size": 0.2}, "whose split has no 'val_size'"),
            ({"test_size": 0.2, "val_size": 0.1}, None),
        ],
    )
    def test_a_sweep_without_validation_data_is_warned_about(self, executor, logs, split, expected):
        executor.context.pipelines_config = {"p": {"split": split} if split else {}}
        _cmd()._warn_if_sweep_without_validation_split(executor)
        warned = [m for m in logs if m.startswith("Sweep on pipeline 'p'")]
        if expected is None:
            assert warned == []
        else:
            assert len(warned) == 1 and expected in warned[0]
