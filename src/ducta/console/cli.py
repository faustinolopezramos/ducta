"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0
"""

import argparse
import os
import re
import signal
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, List, Optional

from loguru import logger

from ducta.console import execution, template
from ducta.console.commands import ExecutionCommands, QualityCommands, handle_config
from ducta.console.core import (
    ExitCode,
    LoggerManager,
    ValidationError,
    parse_iso_date,
    validate_date_range,
)
from ducta.console.validation import (
    validate_enum_field,
    validate_json_string,
    validate_positive_number,
    validate_required_field,
)
from ducta.core.errors import DuctaError as EngineError


def validate_stream_run_arguments(args: argparse.Namespace) -> None:
    validate_enum_field(args.mode, ["sync", "async"], "mode")
    validate_json_string(args.hyperparams, "hyperparams")
    log_level = getattr(args, "log_level", None)
    if log_level:
        validate_enum_field(
            log_level, ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], "log-level"
        )


def validate_stream_status_arguments(args: argparse.Namespace) -> None:
    fmt = getattr(args, "format", None)
    if fmt:
        validate_enum_field(fmt, ["table", "json"], "format")


def validate_stream_stop_arguments(args: argparse.Namespace) -> None:
    timeout = getattr(args, "timeout", 60)
    validate_positive_number(timeout, max_val=3600, field_name="Timeout")


def validate_start_arguments(args: argparse.Namespace) -> None:
    validate_required_field(args.env, "env")
    if not args.pipeline:
        from ducta.console.home import pipeline_hints

        raise ValidationError(
            "Which pipeline? --pipeline is required",
            hints=pipeline_hints(getattr(args, "base_path", None)),
        )
    if args.start_date or args.end_date:
        try:
            args.start_date = parse_iso_date(args.start_date) if args.start_date else None
            args.end_date = parse_iso_date(args.end_date) if args.end_date else None
            validate_date_range(args.start_date, args.end_date)
        except Exception as e:
            raise ValidationError(f"Date validation error: {e}") from e
    if args.validate_only and args.dry_run:
        logger.warning("Both --validate-only and --dry-run specified. Will validate only.")


validate_run_arguments = validate_start_arguments


def validate_template_arguments(args: argparse.Namespace) -> None:
    if getattr(args, "list_templates", False):
        return
    if not getattr(args, "template", None):
        raise ValidationError("--template is required for template generation")
    if not getattr(args, "project_name", None):
        raise ValidationError("--project-name is required for template generation")
    if not re.match(r"^[a-zA-Z0-9_-]+$", args.project_name):
        raise ValidationError(
            "Project name must contain only alphanumeric characters, underscores, or hyphens"
        )
    if getattr(args, "output_path", None):
        output = Path(args.output_path)
        if output.exists() and any(output.iterdir()):
            raise ValidationError(f"Output path '{output}' already exists and is not empty")


def validate_config_arguments(args: argparse.Namespace) -> None:
    if not getattr(args, "config_command", None):
        raise ValidationError(
            "A config subcommand is required (e.g., list-pipelines, validate, schema)"
        )


def validate_ui_arguments(args: argparse.Namespace) -> None:
    port = getattr(args, "port", 8000)
    validate_positive_number(port, max_val=65535, field_name="port")


validate_server_arguments = validate_ui_arguments


def validate_quality_arguments(args: argparse.Namespace) -> None:
    quality_cmd = getattr(args, "quality_command", None)
    if not quality_cmd:
        raise ValidationError(
            "A quality subcommand is required (e.g., list, run, report, trend, score, validate-config)"
        )
    if quality_cmd == "run":
        fmt = getattr(args, "format", "parquet")
        validate_enum_field(fmt, ["parquet", "csv", "json"], "format")
        output_fmt = getattr(args, "output_format", "rich")
        validate_enum_field(output_fmt, ["rich", "json"], "output-format")


def validate_experiment_arguments(args: argparse.Namespace) -> None:
    if not getattr(args, "experiment_command", None):
        raise ValidationError("An experiment subcommand is required (list, runs, show or compare)")


def validate_model_arguments(args: argparse.Namespace) -> None:
    if not getattr(args, "model_command", None):
        raise ValidationError("A model subcommand is required (e.g., promote, gc)")


def validate_profile_arguments(args: argparse.Namespace) -> None:
    validate_required_field(args.input, "input")
    validate_enum_field(args.format, ["parquet", "csv", "json"], "format")
    validate_enum_field(args.strictness, ["strict", "balanced", "lax"], "strictness")
    sample_rows = getattr(args, "sample_rows", None)
    if sample_rows is not None:
        validate_positive_number(sample_rows, field_name="sample-rows")


def validate_init_arguments(args: argparse.Namespace) -> None:
    if not getattr(args, "init_command", None):
        raise ValidationError("An init subcommand is required (e.g., project, ingestion)")


#: Subcommands that keep no log file: ``template`` runs before its project
#: exists; ``ai`` and ``skill`` record what they do elsewhere (drafts, audit).
_PROJECTLESS_SUBCOMMANDS = frozenset({"template", "ai", "skill"})


def _is_projectless(parsed_args: argparse.Namespace) -> bool:
    """``template`` and ``init project`` run before the project they create exists."""
    if parsed_args.subcommand in _PROJECTLESS_SUBCOMMANDS:
        return True
    return (
        parsed_args.subcommand == "init" and getattr(parsed_args, "init_command", None) == "project"
    )


def _log_file_for(parsed_args: argparse.Namespace) -> Optional[str]:
    """Where this command's log goes: ``--log-file``, else the project's ``logs/``.

    The default used to be ``./logs/ducta.log`` relative to wherever the user
    stood, so a run from a project's subfolder, or with ``--base-path``, left
    a stray ``logs/`` there instead of beside the project's data. Outside a
    project there is no default file at all.
    """
    explicit = getattr(parsed_args, "log_file", None)
    if explicit:
        return str(explicit)
    if _is_projectless(parsed_args):
        return None
    from ducta.setting.project.context import find_nearest_project

    start = Path(getattr(parsed_args, "base_path", None) or Path.cwd())
    root = find_nearest_project(start)
    return str(root / "logs" / "ducta.log") if root is not None else None


#: A server's terminal is a log stream: it keeps every line, as it happens.
_CLASSIC_SUBCOMMANDS = frozenset({"ui", "server"})


def _wants_compact(parsed_args: argparse.Namespace) -> bool:
    """The compact view only when asked for: ``DUCTA_CONSOLE=compact``.

    The classic log — every line as it happens — is the default (see ``ux.view``).
    """
    if os.environ.get("DUCTA_CONSOLE", "").strip().lower() != "compact":
        return False
    if parsed_args.subcommand in _CLASSIC_SUBCOMMANDS:
        return False
    if getattr(parsed_args, "verbose", False):
        return False
    return (getattr(parsed_args, "log_level", None) or "INFO").upper() != "DEBUG"


def _wants_known_spark_noise_quieted(parsed_args: argparse.Namespace) -> bool:
    """Every command, unless ``-v`` / ``--log-level DEBUG`` asks to see everything.

    Only `ducta stream run` used to get it, so a 3-node `start` printed the
    scheduler-pool warning once per node (pools Ducta itself creates), plus the
    hostname and native-hadoop notices. The filter applies to local sessions only.
    """
    if not parsed_args.subcommand:
        return False
    if getattr(parsed_args, "verbose", False):
        return False
    return (getattr(parsed_args, "log_level", None) or "INFO").upper() != "DEBUG"


def _report_error(message: str, hints: Optional[List[tuple]] = None) -> None:
    """An error the user must act on: compact block, or the classic log line."""
    from ducta.console.ux import view

    if view.is_compact():
        logger.bind(console=False).error("{}", message)  # the log file keeps it
        view.print_error(message, hints or [])
    else:
        logger.error("Ducta error: {}", message)
        for label, text in hints or []:
            logger.info("  {}: {}", label, text)


#: What a shell reports for a process ended by SIGTERM (128 + 15).
EXIT_SIGTERM = 128 + int(getattr(signal, "SIGTERM", 15))


class TerminationRequested(KeyboardInterrupt):
    """SIGTERM arrived (``docker stop``, systemd, Kubernetes).

    A ``KeyboardInterrupt``, so a termination takes the road Ctrl+C already takes:
    streams are stopped in order, the run certificate says the run was interrupted,
    Spark is shut down. Left to its default, SIGTERM ended the process on the spot:
    no certificate, no stop, semaphores left behind.
    """


def _install_sigterm_handler() -> Optional[Any]:
    """Turn SIGTERM into :class:`TerminationRequested`; returns what to restore.

    Only in the main thread (``signal.signal`` raises elsewhere, and a caller that
    embeds the CLI — a test, a notebook — keeps its own handler). The first signal
    is handled; a second one gets the default action, so a shutdown that hangs can
    still be ended.
    """
    if not hasattr(signal, "SIGTERM") or threading.current_thread() is not threading.main_thread():
        return None

    def _on_sigterm(signum: int, frame: Any) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        raise TerminationRequested()

    try:
        return (signal.signal(signal.SIGTERM, _on_sigterm),)
    except (ValueError, OSError):
        return None


def _restore_sigterm_handler(saved: Optional[Any]) -> None:
    if saved is None:
        return
    try:
        signal.signal(signal.SIGTERM, saved[0] if saved[0] is not None else signal.SIG_DFL)
    except (ValueError, OSError):
        pass


class UnifiedCLI:
    _set_spark_quiet = False

    def run(self, args: Optional[List[str]] = None) -> int:
        from ducta.console.ux.reporter import ConsoleReporter
        from ducta.reporting import set_reporter

        parsed_args: Optional[argparse.Namespace] = None
        original_cwd = Path.cwd()
        previous_reporter = set_reporter(ConsoleReporter())
        saved_sigterm = _install_sigterm_handler()
        try:
            parsed_args = self._parse_and_setup_logging(args)
            return self._dispatch_subcommand(parsed_args)
        except EngineError as e:
            _report_error(str(e), list(getattr(e, "hints", None) or []))
            if parsed_args is not None and getattr(parsed_args, "verbose", False):
                logger.debug(traceback.format_exc())
            return e.exit_code
        except TerminationRequested:
            logger.warning("Terminated (SIGTERM)")
            return EXIT_SIGTERM
        except KeyboardInterrupt:
            logger.warning("Interrupted")
            return ExitCode.GENERAL_ERROR.value
        except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
            # `logger.error` is a no-op when no sink is attached, and there is a
            # real window where that is the case: LoggerManager.setup() calls
            # `logger.remove()` before adding its handlers, so anything raising
            # in between leaves the logger silent. The CLI then exited 1 having
            # printed nothing at all — the least debuggable failure possible.
            # Fall back to stderr whenever the logger cannot speak for itself.
            if not logger._core.handlers:  # type: ignore[attr-defined]
                print(f"Unexpected error: {e}", file=sys.stderr)
                traceback.print_exc(file=sys.stderr)
            else:
                from ducta.console.ux import view

                if view.is_compact():
                    logger.bind(console=False).exception("Unexpected error: {}", e)
                    view.print_error(
                        f"Unexpected error: {type(e).__name__}: {e}",
                        [("details", "run it again with --verbose, or read logs/ducta.log")],
                    )
                else:
                    logger.error("Unexpected error: {}", e)
                    if parsed_args is not None and getattr(parsed_args, "verbose", False):
                        logger.debug(traceback.format_exc())
            return ExitCode.GENERAL_ERROR.value
        finally:
            _restore_sigterm_handler(saved_sigterm)
            try:
                os.chdir(original_cwd)
            except OSError:
                pass
            # Leave the process as it was found: an embedding caller (a test, a
            # notebook) must not inherit the CLI's view or its quiet JVM.
            from ducta.console.ux import view

            view.set_mode(compact=False)
            set_reporter(previous_reporter)
            if self._set_spark_quiet:
                os.environ.pop("DUCTA_SPARK_QUIET", None)

    def _parse_and_setup_logging(self, args: Optional[List[str]]) -> argparse.Namespace:
        from ducta.console.parser import UnifiedArgumentParser
        from ducta.console.ux import view

        parser = UnifiedArgumentParser.create()
        parsed_args = parser.parse_args(args)
        if parsed_args.version and not parsed_args.subcommand:
            return parsed_args
        compact = _wants_compact(parsed_args)
        quiet = bool(getattr(parsed_args, "quiet", False))
        view.set_mode(compact=compact, quiet=quiet)
        if (compact or quiet) and "DUCTA_SPARK_QUIET" not in os.environ:
            # The JVM writes to the terminal on its own; only its own logging
            # configuration quiets it (see setting.session._quiet_log4j_file).
            os.environ["DUCTA_SPARK_QUIET"] = "1"
            self._set_spark_quiet = True
        if _wants_known_spark_noise_quieted(parsed_args) and "DUCTA_SPARK_QUIET" not in os.environ:
            # Harmless Spark warnings (hostname, native-hadoop, GC metrics, the
            # adaptive-execution notice, Ducta's own per-node scheduler pools);
            # see setting.session._KNOWN_NOISE_LOG4J2. `-v` shows them again.
            os.environ["DUCTA_SPARK_QUIET"] = "known"
            self._set_spark_quiet = True
        log_file = _log_file_for(parsed_args) if parsed_args.subcommand else None
        LoggerManager.setup(
            level=getattr(parsed_args, "log_level", "INFO") or "INFO",
            log_file=log_file,
            verbose=bool(getattr(parsed_args, "verbose", False)),
            quiet=quiet,
            file_logging=log_file is not None,
            compact=compact,
        )
        return parsed_args

    def _build_dispatch_table(self):
        """Map each subcommand to its (argument validator, handler)."""
        return {
            "start": (validate_start_arguments, lambda a: ExecutionCommands().handle_start(a)),
            "stream": (None, self._handle_stream_command),
            "template": (validate_template_arguments, self._handle_template_command),
            "config": (validate_config_arguments, lambda a: handle_config(a)),
            # Shortcuts: their parser sets `config_command`, so they are the config commands.
            "list": (None, lambda a: handle_config(a)),
            "check": (None, lambda a: handle_config(a)),
            "ui": (validate_ui_arguments, self._handle_ui_command),
            "server": (validate_server_arguments, self._handle_server_command),
            "quality": (validate_quality_arguments, lambda a: QualityCommands.handle(a)),
            "experiment": (validate_experiment_arguments, self._handle_experiment_command),
            "model": (validate_model_arguments, self._handle_model_command),
            "init": (validate_init_arguments, self._handle_init_command),
            "certify": (None, self._handle_certify_command),
            "profile": (validate_profile_arguments, self._handle_profile_command),
            "intent": (None, self._handle_intent_command),
            "compile": (None, self._handle_compile_command),
            "ai": (None, self._handle_ai_command),
            "skill": (None, self._handle_skill_command),
        }

    def _dispatch_subcommand(self, parsed_args: argparse.Namespace) -> int:
        if parsed_args.version and not parsed_args.subcommand:
            self._print_signature()
            return ExitCode.SUCCESS.value
        subcommand = parsed_args.subcommand
        if subcommand is None:
            # `ducta` alone used to log "Unknown subcommand: None" and exit 1.
            from ducta.console.home import print_home

            print_home()
            return ExitCode.SUCCESS.value
        entry = self._build_dispatch_table().get(subcommand)
        if entry is None:
            logger.error("Unknown subcommand: {}", subcommand)
            return ExitCode.GENERAL_ERROR.value
        validator, handler = entry
        try:
            if validator is not None:
                validator(parsed_args)
            return int(handler(parsed_args))
        except ValidationError as e:
            from ducta.console.ux import view

            if view.is_compact():
                _report_error(str(e), e.hints)
                return ExitCode.VALIDATION_ERROR.value
            from ducta.console.ux.error_analyzer import try_format_error

            if not try_format_error(e, "", scope=None):
                logger.error("Invalid arguments: {}", e)
            for label, text in e.hints:
                logger.info("  {}: {}", label, text)
            return ExitCode.VALIDATION_ERROR.value

    def _handle_experiment_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.mlops_commands import (
            experiment_compare,
            experiment_list,
            experiment_runs,
            experiment_show,
        )

        cmd = getattr(parsed_args, "experiment_command", None)
        where = {
            "env": getattr(parsed_args, "env", None),
            "pipeline_name": getattr(parsed_args, "pipeline", None),
        }
        output_format = getattr(parsed_args, "output_format", "rich")
        if cmd == "list":
            return experiment_list(
                parsed_args.storage_path,
                limit=getattr(parsed_args, "limit", None),
                **where,
            )
        if cmd == "runs":
            return experiment_runs(
                parsed_args.experiment_id,
                parsed_args.storage_path,
                limit=getattr(parsed_args, "limit", None),
                status=getattr(parsed_args, "status", None),
                output_format=output_format,
                **where,
            )
        if cmd == "show":
            return experiment_show(
                parsed_args.run_id,
                parsed_args.storage_path,
                output_format=output_format,
                **where,
            )
        if cmd == "compare":
            return experiment_compare(
                parsed_args.run_ids,
                parsed_args.storage_path,
                output_format=output_format,
                show_internal=getattr(parsed_args, "show_internal", False),
                **where,
            )
        logger.error("Unknown experiment command: {}", cmd)
        return ExitCode.GENERAL_ERROR.value

    def _handle_model_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.mlops_commands import model_gc, model_list, model_promote, model_show

        cmd = getattr(parsed_args, "model_command", None)
        if cmd == "list":
            return model_list(
                parsed_args.storage_path,
                env=getattr(parsed_args, "env", None),
                pipeline_name=getattr(parsed_args, "pipeline", None),
            )
        if cmd == "show":
            return model_show(
                parsed_args.name,
                getattr(parsed_args, "version", None),
                parsed_args.storage_path,
                env=getattr(parsed_args, "env", None),
                pipeline_name=getattr(parsed_args, "pipeline", None),
            )
        if cmd == "promote":
            return model_promote(
                parsed_args.name,
                parsed_args.version,
                parsed_args.stage,
                parsed_args.storage_path,
                force=getattr(parsed_args, "force", False),
                env=getattr(parsed_args, "env", None),
                pipeline_name=getattr(parsed_args, "pipeline", None),
            )
        elif cmd == "gc":
            return model_gc(
                parsed_args.storage_path,
                dry_run=parsed_args.dry_run,
                env=getattr(parsed_args, "env", None),
                pipeline_name=getattr(parsed_args, "pipeline", None),
            )
        logger.error("Unknown model command: {}", cmd)
        return ExitCode.GENERAL_ERROR.value

    def _handle_stream_command(self, parsed_args: argparse.Namespace) -> int:
        stream_cmd = parsed_args.stream_command
        try:
            if stream_cmd == "run":
                validate_stream_run_arguments(parsed_args)
                return execution.run_streaming_pipeline_cli(
                    config=getattr(parsed_args, "config", None),
                    pipeline=parsed_args.pipeline,
                    mode=getattr(parsed_args, "mode", "async"),
                    model_version=getattr(parsed_args, "model_version", None),
                    hyperparams=getattr(parsed_args, "hyperparams", None),
                    transforms_modules=getattr(parsed_args, "transforms_module", []) or [],
                    env=getattr(parsed_args, "env", "base") or "base",
                )
            elif stream_cmd == "plan":
                return execution.plan_streaming_pipeline_cli(
                    config=getattr(parsed_args, "config", None),
                    pipeline=parsed_args.pipeline,
                    env=getattr(parsed_args, "env", "base") or "base",
                    transforms_modules=getattr(parsed_args, "transforms_module", []) or [],
                    format_type=getattr(parsed_args, "output_format", "table"),
                )
            elif stream_cmd == "status":
                validate_stream_status_arguments(parsed_args)
                return execution.get_streaming_pipeline_status_cli(
                    config=getattr(parsed_args, "config", None),
                    execution_id=getattr(parsed_args, "execution_id", None),
                    format_type=getattr(parsed_args, "format", "table"),
                    env=getattr(parsed_args, "env", "base") or "base",
                )
            elif stream_cmd == "stop":
                validate_stream_stop_arguments(parsed_args)
                return execution.stop_streaming_pipeline_cli(
                    config=getattr(parsed_args, "config", None),
                    execution_id=parsed_args.execution_id,
                    timeout=getattr(parsed_args, "timeout", 60),
                    env=getattr(parsed_args, "env", "base") or "base",
                )
            else:
                logger.error("Unknown stream command: {}", stream_cmd)
                return ExitCode.GENERAL_ERROR.value
        except ValidationError as e:
            logger.error(str(e))
            return ExitCode.VALIDATION_ERROR.value
        except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
            logger.error("Unexpected error in streaming logic: {}", e)
            return ExitCode.GENERAL_ERROR.value

    def _handle_ui_command(self, parsed_args: argparse.Namespace) -> int:
        try:
            from ducta.console.ui import launch_ui

            return int(
                launch_ui(
                    host=getattr(parsed_args, "host", "127.0.0.1"),
                    port=getattr(parsed_args, "port", 8000),
                    open_browser=not getattr(parsed_args, "no_browser", False),
                    source=getattr(parsed_args, "source", None),
                    db_path=getattr(parsed_args, "db_path", None),
                    allow_unauthenticated=getattr(parsed_args, "allow_unauthenticated", False),
                )
            )
        except ImportError as e:
            logger.error("The web UI could not start, a dependency is missing: {}", e)
            return ExitCode.DEPENDENCY_ERROR.value
        except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
            logger.error("Error launching UI: {}", e)
            return ExitCode.GENERAL_ERROR.value

    def _handle_server_command(self, parsed_args: argparse.Namespace) -> int:
        if getattr(parsed_args, "server_command", None) != "start":
            logger.error("Unknown server command: {}", getattr(parsed_args, "server_command", None))
            return ExitCode.GENERAL_ERROR.value
        return self._handle_ui_command(parsed_args)

    def _handle_template_command(self, parsed_args: argparse.Namespace) -> int:
        return template.handle_template_command(parsed_args)

    def _handle_init_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.commands.ingestion_cmds import InitCommands

        return InitCommands.handle(parsed_args)

    def _handle_profile_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.commands.profile_cmds import handle_profile

        return handle_profile(parsed_args)

    def _handle_intent_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.commands.intent_cmds import handle_intent

        return handle_intent(parsed_args)

    def _handle_compile_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.commands.intent_cmds import handle_compile

        return handle_compile(parsed_args)

    def _handle_ai_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.commands.ai_cmds import handle_ai

        return handle_ai(parsed_args)

    def _handle_skill_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.commands.skill_cmds import handle_skill

        return handle_skill(parsed_args)

    def _handle_certify_command(self, parsed_args: argparse.Namespace) -> int:
        from ducta.console.commands.certify_cmds import handle_certify

        return handle_certify(parsed_args)

    @staticmethod
    def _print_signature() -> None:
        """``ducta 0.2.0`` — what scripts and bug reports expect from --version."""
        from ducta import __version__

        print(f"ducta {__version__}")


def main() -> int:
    try:
        logger.remove(0)
    except ValueError:
        pass
    cli = UnifiedCLI()
    return cli.run()


if __name__ == "__main__":
    sys.exit(main())
