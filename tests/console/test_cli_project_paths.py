"""Where CLI commands find their project, and where their relative paths land.

Regressions from the console review of 2026-10-16, each checked against a real
scaffolded project:

* ``config --base-path`` worked only before the subcommand;
* ``config convert --out`` wrote relative to the project root, not the cwd;
* ``config pipeline-info`` exited 0 for a pipeline that does not exist;
* ``start --node`` with an unknown node warned, ran, and failed inside the run;
* ``certify`` had no ``--base-path`` and never searched declared environments.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from ducta.console.cli import UnifiedCLI
from ducta.console.core import ExitCode
from ducta.console.parser import UnifiedArgumentParser


@contextmanager
def _cwd(path: Path):
    previous = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


@pytest.fixture(scope="module")
def project(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("ws") / "demo"
    rc = UnifiedCLI().run(
        ["init", "project", "--name", "demo", "--path", str(root), "--layout", "single"]
    )
    assert rc == 0
    (root / "pipelines").mkdir(exist_ok=True)
    return root


def _parse(argv):
    return UnifiedArgumentParser.create().parse_args(argv)


class TestConfigBasePath:
    def test_accepted_before_and_after_the_subcommand(self):
        assert _parse(["config", "--base-path", "A", "validate"]).base_path == "A"
        assert _parse(["config", "validate", "--base-path", "B"]).base_path == "B"
        assert _parse(["config", "validate"]).base_path is None

    def test_validate_with_base_path_after_the_subcommand_runs(self, project):
        with _cwd(project.parent):
            rc = UnifiedCLI().run(["config", "validate", "--base-path", project.name])
        assert rc == ExitCode.SUCCESS.value


class TestConvertOut:
    def test_a_relative_out_is_relative_to_where_the_user_stands(self, project):
        here = project / "notes"  # a subfolder the project loader does not read
        here.mkdir(exist_ok=True)
        with _cwd(here):
            rc = UnifiedCLI().run(["config", "convert", "--to", "json", "--out", "converted"])
        assert rc == ExitCode.SUCCESS.value
        assert (here / "converted").is_dir()
        assert not (project / "converted").exists()


class TestPipelineInfo:
    def test_an_unknown_pipeline_is_an_error(self, project):
        with _cwd(project):
            rc = UnifiedCLI().run(["config", "pipeline-info", "--pipeline", "nope"])
        assert rc == ExitCode.VALIDATION_ERROR.value

    def test_a_known_pipeline_succeeds(self, project):
        with _cwd(project):
            rc = UnifiedCLI().run(["config", "pipeline-info", "--pipeline", "etl"])
        assert rc == ExitCode.SUCCESS.value


class TestUnknownNode:
    def test_fails_before_running(self, project):
        with _cwd(project):
            rc = UnifiedCLI().run(
                ["start", "--env", "dev", "--pipeline", "etl", "--node", "transfrom", "--dry-run"]
            )
        assert rc == ExitCode.VALIDATION_ERROR.value

    def test_a_node_of_the_pipeline_is_accepted(self, project):
        with _cwd(project):
            rc = UnifiedCLI().run(
                ["start", "--env", "dev", "--pipeline", "etl", "--node", "transform", "--dry-run"]
            )
        assert rc == ExitCode.SUCCESS.value


class TestCertify:
    def test_every_subcommand_takes_base_path(self):
        assert _parse(["certify", "list", "--base-path", "p"]).base_path == "p"
        assert _parse(["certify", "show", "--run-id", "x", "--base-path", "p"]).base_path == "p"
        assert _parse(["certify", "verify", "--run-id", "x", "--base-path", "p"]).base_path == "p"
        assert _parse(["certify", "diff", "a", "b", "--base-path", "p"]).base_path == "p"

    def test_declared_environments_are_searched(self, monkeypatch, project):
        from ducta.core.certificate import search_environments
        from ducta.setting.environments import DEFAULT_ENVIRONMENTS

        declared = SimpleNamespace(project=SimpleNamespace(environments=["qa", "dev"]))
        monkeypatch.setattr(
            "ducta.setting.project.loader.validate_project", lambda root, *a, **k: declared
        )
        envs = search_environments(project)
        assert envs == [*DEFAULT_ENVIRONMENTS, "qa"]

    def test_list_works_from_outside_the_project(self, project):
        with _cwd(project.parent):
            rc = UnifiedCLI().run(["certify", "list", "--base-path", project.name])
        assert rc == ExitCode.SUCCESS.value


class TestStreamStatusFromJournal:
    """`stream status` reads the runs on disk: no engine, so it sees other terminals."""

    def _journal(self, tmp_path, status="running", pid=None):
        import json
        import os
        import socket

        run_dir = tmp_path / "events" / "run1"
        run_dir.mkdir(parents=True)
        (run_dir / "run.json").write_text(
            json.dumps(
                {
                    "pipeline": "events",
                    "run_id": "run1abcdef",
                    "execution_id": "exec1",
                    "nodes": ["ingest"],
                    "status": status,
                    "started_at": "2026-12-18T00:00:00+00:00",
                    "pid": pid or os.getpid(),
                    "host": socket.gethostname(),
                }
            )
        )
        (run_dir / "batches.jsonl").write_text(
            json.dumps({"kind": "progress", "node": "ingest", "batch_id": 0, "rows": 4}) + "\n"
        )

    def test_a_running_stream_of_another_process_is_listed(self, monkeypatch, tmp_path, capsys):
        from ducta.console import execution
        from ducta.stream import journal

        self._journal(tmp_path)
        monkeypatch.setattr(execution, "_load_streaming_context", lambda config, env: None)
        monkeypatch.setattr(journal, "journal_base", lambda context: str(tmp_path))

        assert execution.get_streaming_pipeline_status_cli(None, pipeline="events") == 0
        out = capsys.readouterr().out
        assert "events" in out and "running" in out and "run1abcd" in out
        assert "ingest" in out and "Ctrl+C" in out

    def test_json_carries_the_node_totals(self, monkeypatch, tmp_path, capsys):
        import json

        from ducta.console import execution
        from ducta.stream import journal

        self._journal(tmp_path, status="stopped")
        monkeypatch.setattr(execution, "_load_streaming_context", lambda config, env: None)
        monkeypatch.setattr(journal, "journal_base", lambda context: str(tmp_path))

        code = execution.get_streaming_pipeline_status_cli(
            None, pipeline="events", format_type="json"
        )
        runs = json.loads(capsys.readouterr().out)
        assert code == 0 and runs[0]["status"] == "stopped"
        assert runs[0]["node_totals"]["ingest"]["rows_in"] == 4


class TestSweepExitCode:
    def test_a_failed_trial_exits_like_a_failed_run(self):
        from ducta.console.commands.execution_cmds import ExecutionCommands

        rc = ExecutionCommands._report_sweep_result("s1", total=3, failures=1)
        assert rc == ExitCode.EXECUTION_ERROR.value


class TestWrapperExtras:
    @pytest.mark.parametrize(
        "module, extra",
        [
            ("databricks", "databricks"),
            ("pyspark", "spark"),
        ],
    )
    def test_a_missing_module_names_its_extra(self, module, extra):
        from ducta.console.wrapper import _identify_feature_for_module

        assert _identify_feature_for_module(module) == extra

    def test_the_web_server_and_the_ai_layer_are_not_extras(self):
        # They moved to the ducta-server package (0.4.0): no extra of ducta brings them.
        from ducta.console.wrapper import (
            _get_missing_dependency_message,
            _identify_feature_for_module,
        )

        assert _identify_feature_for_module("fastapi") is None
        assert _identify_feature_for_module("httpx") is None
        assert 'pip install "ducta[spark]"' in _get_missing_dependency_message("pyspark", "spark")


class TestSearchTrialsReuseWhatComesBeforeTraining:
    """UX/DX review 2026-12-17: every trial re-ran the feature node (6 reads of the
    source for 6 trials). Trials 2+ now run the training nodes and what reads them."""

    def _cmd(self, nodes_config):
        from types import SimpleNamespace

        from ducta.console.commands.execution_cmds import ExecutionCommands

        exec_obj = SimpleNamespace(
            get_pipeline_info=lambda name: {"nodes": list(nodes_config)},
            context=SimpleNamespace(nodes_config=nodes_config),
        )
        cmd = SimpleNamespace(config=SimpleNamespace(pipeline="p"))
        return ExecutionCommands._trial_nodes(cmd, exec_obj)

    def test_the_training_node_and_its_descendants(self):
        nodes = {
            "features": {"output": ["silver.f"]},
            "train": {"input": ["silver.f"], "output": ["gold.m"], "ml_stage": "training"},
            "report": {"input": ["gold.m"], "output": ["gold.r"]},
        }
        assert self._cmd(nodes) == ["train", "report"]

    def test_no_training_node_runs_everything(self):
        nodes = {"a": {"output": ["x"]}, "b": {"input": ["x"], "output": ["y"]}}
        assert self._cmd(nodes) is None


class TestAMissingServingModelStopsBeforeSpark:
    """UX/DX review 2026-12-17: `start -p score` with no model in production started
    Spark, read and checked the input, then failed. It now stops first, and names
    the pipeline that trains the model when `retrain.run` says which."""

    def _cmd(self, steps, missing, monkeypatch):
        from types import SimpleNamespace

        from ducta.console.commands.execution_cmds import ExecutionCommands
        from ducta.core import preflight

        monkeypatch.setattr(preflight, "missing_serving_models", lambda context, nodes: missing)
        exec_obj = SimpleNamespace(
            plan_pipeline_chain=lambda *a, **k: steps,
            get_pipeline_info=lambda name: {"nodes": ["score"]},
            context=SimpleNamespace(pipelines_config={"score": {"retrain": {"run": "train"}}}),
        )
        config = SimpleNamespace(
            pipeline="score", node=None, start_date=None, end_date=None, only=False, env="dev"
        )
        return ExecutionCommands._serving_model_missing(SimpleNamespace(config=config), exec_obj)

    def test_a_missing_model_stops_the_run_and_names_the_trainer(self, monkeypatch):
        from ducta.console.commands import execution_cmds

        lines = []
        monkeypatch.setattr(execution_cmds.logger, "info", lambda m, *a: lines.append(a))
        assert self._cmd([("score", "run")], ["Node 'score': no production"], monkeypatch)
        assert (" -e dev", "train") in lines

    def test_nothing_missing_runs(self, monkeypatch):
        assert not self._cmd([("score", "run")], [], monkeypatch)

    def test_an_upstream_pipeline_that_runs_first_may_register_it(self, monkeypatch):
        steps = [("train", "run"), ("score", "run")]
        assert not self._cmd(steps, ["Node 'score': no production"], monkeypatch)
