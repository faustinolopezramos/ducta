"""
Copyright 2025 Faustino Lopez Ramos.

SPDX-License-Identifier: Apache-2.0

What a new user meets first: a project that checks clean, a run that stops early
and once when it cannot work, and a terminal without bookkeeping lines.
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from loguru import logger

from ducta.console.core import ExitCode
from ducta.console.templates import TemplateGenerator, TemplateType


def _generate(root: Path, template: TemplateType) -> Path:
    TemplateGenerator(root).generate_project(template, "proj")
    return root


class TestANewProjectChecksClean:
    @pytest.mark.parametrize("template", list(TemplateType))
    def test_no_owner_or_spark_warning(self, tmp_path, monkeypatch, template):
        """Every template names an owner and sets ANSI and the time zone: `ducta check`
        on a project just created used to warn about both."""
        import ducta.runtime_check as runtime_check
        from ducta.setting.governance import governance_problems
        from ducta.setting.project.loader import validate_project

        monkeypatch.setattr(runtime_check, "_version", lambda name: "4.2.0")
        root = _generate(tmp_path, template)
        project = validate_project(root)
        assert governance_problems(project) == []
        spark_config = project.project.settings.get("spark_config") or {}
        assert runtime_check.config_warnings(spark_config) == ()

    def test_init_offers_ml_scoring(self, tmp_path):
        from ducta.console.cli import UnifiedCLI

        target = tmp_path / "scoring"
        rc = UnifiedCLI().run(
            ["init", "project", "--name", "scoring", "--type", "ml-scoring", "--path", str(target)]
        )
        assert rc == ExitCode.SUCCESS.value
        pipelines = {p.stem for p in (target / "pipelines").glob("*.yaml")}
        assert {"train", "score"} <= pipelines


class TestMissingSourceFile:
    def _context(self, filepath: str) -> SimpleNamespace:
        return SimpleNamespace(
            input_config={"raw": {"filepath": filepath, "format": "csv"}},
            pipelines_config={"etl": {"nodes": ["load"]}},
            nodes_config={"load": {"input": ["raw"], "output": ["clean"]}},
        )

    def _warnings(self, tmp_path, filepath: str) -> list:
        from ducta.core.preflight import PreflightReport, _check_source_paths

        report = PreflightReport("etl")
        context = self._context(filepath)
        _check_source_paths(report, context, context.nodes_config, tmp_path)
        return report.warnings

    def test_a_missing_local_file_is_named(self, tmp_path):
        (warning,) = self._warnings(tmp_path, "data/input.csv")
        assert "'raw'" in warning and "data/input.csv" in warning and "skip" in warning

    def test_a_file_that_is_there_is_fine(self, tmp_path):
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "input.csv").write_text("a\n1\n")
        assert self._warnings(tmp_path, "data/input.csv") == []

    @pytest.mark.parametrize(
        "filepath",
        ["s3://bucket/input.csv", "${paths.input}/input.csv", "data/*.csv", "dbfs:/mnt/in.csv"],
    )
    def test_remote_templated_and_wildcard_paths_are_not_looked_at(self, tmp_path, filepath):
        assert self._warnings(tmp_path, filepath) == []

    def test_relative_paths_start_at_the_project_not_the_cwd(self, tmp_path, monkeypatch):
        from ducta.core.preflight import PreflightReport, _check_source_paths, _project_dir

        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "input.csv").write_text("a\n1\n")
        context = self._context("data/input.csv")
        context._config_file_path = str(tmp_path / "ducta.yaml")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        report = PreflightReport("etl")
        _check_source_paths(report, context, context.nodes_config, _project_dir(context, None))
        assert report.warnings == []

    def test_a_dataset_a_node_writes_is_not_a_source(self, tmp_path):
        from ducta.core.preflight import PreflightReport, _check_source_paths

        context = self._context("data/input.csv")
        context.nodes_config["make"] = {"output": ["raw"]}
        context.pipelines_config["etl"]["nodes"] = ["make", "load"]
        report = PreflightReport("etl")
        _check_source_paths(report, context, {"load": context.nodes_config["load"]}, tmp_path)
        assert report.warnings == []


class TestPySparkMissing:
    def _context(self, **kw) -> SimpleNamespace:
        base = {
            "execution_mode": "local",
            "global_config": {},
            "input_config": {"raw": {"filepath": "data/in.csv"}},
            "output_config": {},
            "nodes_config": {},
        }
        base.update(kw)
        return SimpleNamespace(**base)

    def test_spark_is_the_default_engine(self):
        from ducta.console.commands.config_cmds import _uses_spark

        assert _uses_spark(self._context(), {})
        pandas_only = self._context(global_config={"engine": "pandas"})
        assert not _uses_spark(pandas_only, pandas_only.global_config)

    def test_start_says_it_once_and_runs_nothing(self, monkeypatch):
        import ducta.runtime_check as runtime_check
        from ducta.console.commands.execution_cmds import ExecutionCommands

        monkeypatch.setattr(runtime_check, "_version", lambda name: None)
        messages: list = []
        logger.enable("ducta")
        handler = logger.add(messages.append, level="ERROR", format="{message}")
        try:
            assert ExecutionCommands._spark_missing(self._context()) is True
        finally:
            logger.remove(handler)
        assert len(messages) == 1 and "pip install 'ducta[spark]'" in messages[0]

    def test_installed_or_remote_is_left_alone(self, monkeypatch):
        import ducta.runtime_check as runtime_check
        from ducta.console.commands.execution_cmds import ExecutionCommands

        monkeypatch.setattr(runtime_check, "_version", lambda name: "4.2.0")
        assert ExecutionCommands._spark_missing(self._context()) is False
        monkeypatch.setattr(runtime_check, "_version", lambda name: None)
        remote = self._context(execution_mode="databricks")
        assert ExecutionCommands._spark_missing(remote) is False


class TestTheTerminalShowsNoBookkeeping:
    def test_node_status_stays_off_the_terminal(self, monkeypatch):
        """ducta-server reads `[node_status]` from its own sink; the terminal already
        shows the same as "▸ node" / "✓ node"."""
        from rich.console import Console

        from ducta.console.ux.rich_logger import RichLoggerManager

        terminal = io.StringIO()
        monkeypatch.setattr(
            RichLoggerManager,
            "get_error_console",
            classmethod(lambda cls: Console(file=terminal, width=200)),
        )
        other: list = []
        logger.remove()
        logger.enable("ducta")
        RichLoggerManager._add_rich_handler("INFO", verbose=False, show_path=False)
        logger.add(other.append, level="INFO", format="{message}")
        try:
            logger.bind(console=False).info("[node_status] node_id=load status=running")
            logger.info("plain line")
        finally:
            logger.remove()
        assert "plain line" in terminal.getvalue()
        assert "[node_status]" not in terminal.getvalue()
        assert any("[node_status]" in m for m in other)


class TestStreamCommandsFindTheProject:
    @pytest.mark.parametrize("flag", ["--base-path", "--config", "-c"])
    def test_base_path_like_every_other_command(self, flag):
        from ducta.console.parser import UnifiedArgumentParser

        args = UnifiedArgumentParser.create().parse_args(
            ["stream", "plan", "-p", "events", flag, "/somewhere"]
        )
        assert args.config == "/somewhere"
