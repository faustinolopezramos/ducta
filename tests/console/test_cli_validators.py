"""What the CLI refuses before anything runs, and where ``model``/``stream`` send each subcommand.

Each refusal is a ``ValidationError`` with the message the user reads; a subcommand that
is dispatched reaches the function that does the work with the arguments it was given.
"""

from __future__ import annotations

import argparse

import pytest

from ducta.console import cli
from ducta.console.cli import (
    UnifiedCLI,
    validate_start_arguments,
    validate_stream_run_arguments,
    validate_stream_status_arguments,
    validate_template_arguments,
)
from ducta.console.core import ExitCode, ValidationError


def _ns(**kw) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def _start(**kw) -> argparse.Namespace:
    base = {
        "env": "dev",
        "pipeline": "p",
        "start_date": None,
        "end_date": None,
        "validate_only": False,
        "dry_run": False,
        "base_path": None,
    }
    return _ns(**{**base, **kw})


class TestStart:
    def test_no_pipeline_asks_which_and_lists_the_project_pipelines(self, tmp_path):
        (tmp_path / "pipelines").mkdir()
        (tmp_path / "ducta.yaml").write_text(
            "version: 2\nproject: h\npaths: {input: data, output: out}\n"
            "environments: {dev: {}}\n"
        )
        (tmp_path / "catalog.yaml").write_text("raw.a: {format: csv, path: data/a}\n")
        (tmp_path / "pipelines" / "etl.yaml").write_text(
            "requires_dates: false\nnodes:\n  n:\n    run: m:f\n" "    inputs: {df: raw.a}\n"
        )
        with pytest.raises(ValidationError, match="Which pipeline") as e:
            validate_start_arguments(_start(pipeline=None, base_path=str(tmp_path)))
        assert ("e.g.", "ducta start -e dev -p etl") in e.value.hints

    def test_dates_are_normalised(self):
        args = _start(start_date="2026-01-01", end_date="2026-01-31")
        validate_start_arguments(args)
        assert (str(args.start_date), str(args.end_date)) == ("2026-01-01", "2026-01-31")

    def test_an_end_before_the_start_is_refused(self):
        with pytest.raises(ValidationError, match="Date validation error"):
            validate_start_arguments(_start(start_date="2026-02-01", end_date="2026-01-01"))

    def test_a_date_that_is_not_a_date_is_refused(self):
        with pytest.raises(ValidationError, match="Date validation error"):
            validate_start_arguments(_start(start_date="yesterday"))


class TestStream:
    @pytest.mark.parametrize(
        "args, field",
        [
            ({"mode": "later", "hyperparams": None}, "mode"),
            ({"mode": "sync", "hyperparams": "{bad"}, "hyperparams"),
            ({"mode": "sync", "hyperparams": None, "log_level": "LOUD"}, "log-level"),
        ],
    )
    def test_run_refuses_a_bad_value(self, args, field):
        with pytest.raises(ValidationError, match=field):
            validate_stream_run_arguments(_ns(**args))

    def test_status_takes_table_or_json(self):
        validate_stream_status_arguments(_ns(format="json"))
        with pytest.raises(ValidationError, match="format"):
            validate_stream_status_arguments(_ns(format="xml"))


class TestTemplate:
    def test_list_templates_needs_nothing_else(self):
        validate_template_arguments(_ns(list_templates=True))

    @pytest.mark.parametrize(
        "args, message",
        [
            ({}, "--template is required"),
            ({"template": "medallion_basic"}, "--project-name is required"),
            ({"template": "medallion_basic", "project_name": "my shop"}, "alphanumeric"),
        ],
    )
    def test_what_is_missing_or_wrong_is_named(self, args, message):
        with pytest.raises(ValidationError, match=message):
            validate_template_arguments(_ns(**args))

    def test_a_non_empty_output_folder_is_refused(self, tmp_path):
        (tmp_path / "keep.txt").write_text("x")
        args = _ns(template="medallion_basic", project_name="shop", output_path=str(tmp_path))
        with pytest.raises(ValidationError, match="already exists and is not empty"):
            validate_template_arguments(args)


class TestModelDispatch:
    @pytest.mark.parametrize(
        "command, called",
        [
            ("list", "model_list"),
            ("show", "model_show"),
            ("promote", "model_promote"),
            ("gc", "model_gc"),
        ],
    )
    def test_each_subcommand_reaches_its_function(self, monkeypatch, command, called):
        import ducta.console.mlops_commands as mlops

        calls = []
        for name in ("model_list", "model_show", "model_promote", "model_gc"):
            monkeypatch.setattr(mlops, name, lambda *a, _n=name, **k: calls.append(_n) or 0)
        args = _ns(
            model_command=command,
            storage_path="s",
            name="m",
            version="1",
            stage="production",
            dry_run=True,
        )
        assert UnifiedCLI()._handle_model_command(args) == 0
        assert calls == [called]

    def test_an_unknown_subcommand_is_a_general_error(self):
        assert (
            UnifiedCLI()._handle_model_command(_ns(model_command="x"))
            == ExitCode.GENERAL_ERROR.value
        )


class TestStreamDispatch:
    @pytest.mark.parametrize(
        "command, called",
        [
            ("run", "run_streaming_pipeline_cli"),
            ("plan", "plan_streaming_pipeline_cli"),
            ("reset", "reset_streaming_pipeline_cli"),
            ("status", "get_streaming_pipeline_status_cli"),
            ("stop", "stop_streaming_pipeline_cli"),
        ],
    )
    def test_each_subcommand_reaches_its_function(self, monkeypatch, command, called):
        calls = []
        for name in (
            "run_streaming_pipeline_cli",
            "plan_streaming_pipeline_cli",
            "reset_streaming_pipeline_cli",
            "get_streaming_pipeline_status_cli",
            "stop_streaming_pipeline_cli",
        ):
            monkeypatch.setattr(cli.execution, name, lambda _n=name, **k: calls.append(_n) or 0)
        args = _ns(
            stream_command=command, pipeline="p", mode="async", hyperparams=None, execution_id="e"
        )
        assert UnifiedCLI()._handle_stream_command(args) == 0
        assert calls == [called]

    def test_a_bad_argument_is_a_validation_error(self):
        args = _ns(stream_command="run", pipeline="p", mode="later", hyperparams=None)
        assert UnifiedCLI()._handle_stream_command(args) == ExitCode.VALIDATION_ERROR.value

    def test_a_crash_is_a_general_error_not_a_traceback(self, monkeypatch):
        def boom(**_kw):
            raise RuntimeError("jvm gone")

        monkeypatch.setattr(cli.execution, "plan_streaming_pipeline_cli", boom)
        args = _ns(stream_command="plan", pipeline="p")
        assert UnifiedCLI()._handle_stream_command(args) == ExitCode.GENERAL_ERROR.value

    def test_an_unknown_subcommand_is_a_general_error(self):
        args = _ns(stream_command="x", pipeline="p")
        assert UnifiedCLI()._handle_stream_command(args) == ExitCode.GENERAL_ERROR.value
