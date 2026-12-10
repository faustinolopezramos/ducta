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

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional, Union

from loguru import logger  # type: ignore

from ducta.console import stream_view
from ducta.console.config import ConfigManager
from ducta.console.core import ConfigurationError, ExitCode, ValidationError
from ducta.console.ux.error_analyzer import try_format_error

try:
    from ducta.console.ux.rich_logger import RichLoggerManager, print_process_separator

    _RICH_AVAILABLE = True
except ImportError:
    _RICH_AVAILABLE = False
from ducta.core import DuctaError, PipelineExecutor
from ducta.core.executors.streaming_control import require_streaming_pipeline
from ducta.core.results import PipelineRunResult, RunStatus
from ducta.setting.contexts import Context
from ducta.setting.exceptions import ConfigurationError as SettingConfigurationError
from ducta.setting.project.loader import load_project_v2
from ducta.setting.project.overlay import EnvironmentTypoError


def report_run_outcome(
    result: PipelineRunResult, *, pipeline: Optional[str] = None, elapsed: Optional[float] = None
) -> int:
    """Log what a finished run actually did and return the matching exit code.

    Not every unsuccessful outcome raises. A ``skip_downstream`` quality gate and
    a run whose nodes had absent inputs both let ``run_pipeline`` return
    normally, so a caller that only wraps the call in ``try/except`` reports exit
    0 for a run that did not do its work.

    This lived inline in one of the five call sites; the other four discarded the
    result entirely. It is shared so that "what does this outcome mean" is
    answered once.
    """
    name = pipeline or result.pipeline
    code = _outcome_code(result)

    from ducta.console.ux import view

    if view.is_compact():
        # The same facts, as a summary: blocked and skipped nodes, the certificate.
        view.print_run_summary(result, elapsed or 0.0)
        return code

    retrain = result.retrain or {}
    if retrain.get("skipped"):
        logger.info(
            "Retrain of '{}' not run ({}): {} failed",
            retrain.get("pipeline"),
            retrain["skipped"],
            ", ".join(retrain.get("checks") or []),
        )
    elif _retrain_unsuccessful(retrain):
        logger.error(
            "{} failed, and the retrain of '{}' did not succeed (run {}, {}){}",
            ", ".join(retrain.get("checks") or []),
            retrain.get("pipeline"),
            retrain.get("run_id"),
            retrain.get("status"),
            f": {retrain['error']}" if retrain.get("error") else "",
        )
    elif retrain:
        logger.success(
            "{} failed: retrained with '{}' (run {})",
            ", ".join(retrain.get("checks") or []),
            retrain.get("pipeline"),
            retrain.get("run_id"),
        )

    if result.reused_pipelines:
        logger.info(
            "Reused {} materialized upstream pipeline(s): {}",
            len(result.reused_pipelines),
            ", ".join(result.reused_pipelines),
        )

    # Gate before skip, matching PipelineRunResult.resolve_status. A blocking
    # gate cascades skips onto its descendants, so both collections are
    # populated and only one of them names the *cause*.
    if result.gate_blocked:
        for node_name, info in result.gate_blocked.items():
            logger.warning(
                "Node '{}' was blocked by its quality gate: {}",
                node_name,
                info.get("error", "blocked") if isinstance(info, dict) else info,
            )
        for node_name, reason in result.skipped.items():
            logger.warning("Node '{}' was skipped as a consequence: {}", node_name, reason)
        return ExitCode.EXECUTION_ERROR.value

    if result.skipped:
        for node_name, reason in result.skipped.items():
            logger.warning("Node '{}' was skipped (missing dependencies): {}", node_name, reason)
        logger.error(
            "Pipeline '{}' did not complete: {} node(s) skipped for missing inputs",
            name,
            len(result.skipped),
        )
        # Used to be SUCCESS. A run that skipped its work is not a run that did
        # it, and exit 0 meant no script wrapping `ducta` could tell them apart.
        return ExitCode.DEPENDENCY_ERROR.value

    if _RICH_AVAILABLE:
        try:
            console = RichLoggerManager.get_console()
            if console.quiet:
                # `-q`: one line says the run did its work, and where its evidence is.
                RichLoggerManager.get_error_console().print(
                    _quiet_success_line(name, result), markup=False, highlight=False
                )
            else:
                console.print()
                print_process_separator(
                    "success", "EXECUTION COMPLETED", f"Pipeline: {name}", console
                )
                console.print()
        except Exception:  # noqa: BLE001 — decoration must never change the outcome
            pass

    logger.success("Ducta pipeline execution completed successfully")
    return ExitCode.SUCCESS.value


def _quiet_success_line(name: str, result: PipelineRunResult) -> str:
    """``✓ etl completed · 3 nodes · certificate <path>`` for ``-q``."""
    parts = [f"✓ {name} completed"]
    nodes = getattr(result, "nodes", None) or []
    if nodes:
        parts.append(f"{len(nodes)} nodes")
    if result.certificate_path:
        parts.append(f"certificate {result.certificate_path}")
    return " · ".join(parts)


def _outcome_code(result: PipelineRunResult) -> int:
    """Gate before skip, as in ``PipelineRunResult.resolve_status``."""
    if result.gate_blocked:
        return ExitCode.EXECUTION_ERROR.value
    if result.skipped:
        return ExitCode.DEPENDENCY_ERROR.value
    if _retrain_unsuccessful(result.retrain or {}):
        # The scoring run did its work, but the retrain its failed checks asked for
        # did not: production still serves the model that drifted.
        return ExitCode.EXECUTION_ERROR.value
    return ExitCode.SUCCESS.value


def _retrain_unsuccessful(retrain: Dict[str, Any]) -> bool:
    """A retrain that ran and did not complete — failed, gate-blocked or skipped.

    Only ``failed`` counted: a training run its own gate blocked was reported as
    "retrained", with exit code 0.
    """
    if not retrain or retrain.get("skipped"):
        return False
    return retrain.get("status") != RunStatus.SUCCESS.value


class ContextInitializer:
    def __init__(self, config_manager: ConfigManager):
        self.config_manager = config_manager

    def initialize(self, env: str) -> Context:
        try:
            from ducta.console.ux import view

            if _RICH_AVAILABLE and not view.is_compact():
                console = RichLoggerManager.get_console()
                console.print()
                print_process_separator(
                    "configuration", "LOADING CONFIGURATION", f"Environment: {env}", console
                )
                console.print()
        except Exception:  # noqa: BLE001 — ignored: the CLI reports it instead of a traceback
            pass

        try:
            root = self.config_manager.project_root
            if root is None:
                raise ConfigurationError(
                    f"No Ducta project found in {Path(self.config_manager.base_path).resolve()}"
                )
            return load_project_v2(root, env)
        except ConfigurationError:
            raise
        except EnvironmentTypoError as e:
            # An argument, not the project, is wrong: exit 3, like an unknown pipeline.
            raise ValidationError(
                f"Environment '{e.environment}' is not declared in ducta.yaml. "
                f"Did you mean '{e.suggestion}'?",
                hints=[("environments", ", ".join(e.declared))],
            ) from e
        except SettingConfigurationError as e:
            # Invalid format-2 files: the message already names file and line.
            raise ConfigurationError(str(e)) from e
        except Exception as e:
            try_format_error(e, str(env), scope="environment")
            raise ConfigurationError(f"Context initialization failed: {e}") from e


def load_context(path: Optional[Union[str, Path]] = None, env: Optional[str] = None) -> Context:
    """The Context of the project containing ``path`` (a file or directory; default: cwd)."""
    start = Path(path) if path else Path.cwd()
    if start.is_file():
        start = start.parent
    return ContextInitializer(ConfigManager(str(start))).initialize(env or "base")


def _load_streaming_context(config: Optional[Union[str, Path]], env: str = "base") -> Context:
    """The project for a streaming command: --config names ducta.yaml (or any file in
    the project), or is omitted inside the project."""
    return load_context(config, env)


#: A stream lives in the process that started it: these commands, a new process,
#: never see one started elsewhere. Say where to look instead of only "not found".
_OTHER_PROCESS_HINT = (
    "A stream started with `ducta stream run` runs in that terminal: stop it there "
    "with Ctrl+C. A stream started from the web app (`ducta-server ui`): see it with "
    "GET /api/executions/<id>/streaming and stop it with POST /api/executions/<id>/cancel, "
    "or from the web app."
)

#: How often a foreground stream checks whether its queries are still running.
_FOREGROUND_POLL_SECONDS = 5.0
#: Polls in a row without an answer before the foreground gives the pipeline up as lost.
_FOREGROUND_MAX_UNANSWERED = 3
#: How long to wait, once every query has ended, for the run to be closed (sealed).
_FOREGROUND_CLOSE_SECONDS = 30.0


def _print_closing_summary(executor: PipelineExecutor, execution_id: str) -> None:
    """What the stream processed, once it has stopped (best effort: never changes the exit code)."""
    try:
        status = executor.get_streaming_pipeline_status(execution_id)
        text = stream_view.render_final_summary(status) if isinstance(status, dict) else ""
        if text:
            print(text)
    except Exception as e:  # noqa: BLE001
        logger.debug("Could not print the closing summary: {}", e)


def _failed_stream_nodes(status: Any) -> Dict[str, str]:
    """Nodes of a stream that failed for good: never started, or gave up restarting."""
    if not isinstance(status, dict):
        return {}
    return {str(k): str(v) for k, v in (status.get("failed_nodes") or {}).items()}


def _stopped_code(
    executor: PipelineExecutor, execution_ids: Any, interrupt: BaseException, pipeline: str
) -> int:
    """The exit code of a stream stopped by Ctrl+C or SIGTERM.

    Stopping is how a running stream ends, so a clean stop is not a failure, but:
    a node that had failed for good still fails the run (4), and SIGTERM exits 143
    like every other command. Both used to exit 0.
    """
    from ducta.console.cli import EXIT_SIGTERM, TerminationRequested

    for execution_id in execution_ids:
        failed = _failed_stream_nodes(executor.get_streaming_pipeline_status(execution_id))
        for node, reason in sorted(failed.items()):
            logger.error("Streaming node '{}' had failed: {}", node, reason)
        if failed:
            logger.error(
                "Streaming pipeline '{}' stopped with {} failed node(s).", pipeline, len(failed)
            )
            return ExitCode.EXECUTION_ERROR.value
    if isinstance(interrupt, TerminationRequested):
        return EXIT_SIGTERM
    return ExitCode.SUCCESS.value


def _stop_after_interrupt(
    executor: PipelineExecutor, pipeline: str, interrupt: Optional[BaseException] = None
) -> int:
    """Ctrl+C while ``--mode sync`` waits inside the engine: stop what this process runs.

    Without it the interrupt reached the top of the CLI: "Interrupted", exit 1, the
    queries never stopped gracefully and no summary was printed.
    """
    logger.info("Stopping streaming pipeline '{}'...", pipeline)
    execution_ids = executor.get_running_execution_ids()
    if not execution_ids:
        # Interrupted before any query registered (or after they all ended): nothing was
        # stopped, so this is not reported as a clean stop.
        logger.warning(
            "Streaming pipeline '{}' was interrupted before any query was running; "
            "nothing to stop.",
            pipeline,
        )
        return ExitCode.EXECUTION_ERROR.value
    stopped = [executor.stop_streaming_pipeline(i, graceful=True) for i in execution_ids]
    if not all(stopped):
        logger.error("Streaming pipeline '{}' did not stop cleanly.", pipeline)
        return ExitCode.EXECUTION_ERROR.value
    logger.info("Streaming pipeline '{}' stopped.", pipeline)
    for execution_id in execution_ids:
        _print_closing_summary(executor, execution_id)
    return _stopped_code(executor, execution_ids, interrupt or KeyboardInterrupt(), pipeline)


def _stay_in_foreground(
    executor: PipelineExecutor, pipeline: str, execution_id: str, env: str = "base"
) -> int:
    """Keep this process — and the queries running inside it — alive until they end.

    The queries run in this process's Spark session. Returning after startup, as
    the command used to, ended the process and killed them before they wrote
    anything. Ctrl+C stops them gracefully; a finite trigger ends on its own.
    """
    # Before the first look: right after starting, no query is active yet, and
    # "none active" would read as "all done".
    executor.wait_for_streaming_startup(execution_id, timeout=300.0)
    # What started, then a table now and then (and when a node changes): the log stays
    # as it was, this is added to it.
    reporter = stream_view.LiveReporter()
    first = executor.get_streaming_pipeline_status(execution_id)
    if isinstance(first, dict) and first:
        print(stream_view.render_start_summary(first, pipeline, env))
    else:
        print(
            f"Streaming pipeline '{pipeline}' is running (execution ID: {execution_id}). "
            "Press Ctrl+C to stop it."
        )
    unanswered = 0
    try:
        while True:
            status = executor.get_streaming_pipeline_status(execution_id)
            if not isinstance(status, dict) or not status:
                # Not "done": the engine did not answer (the facade turns a failed lookup
                # into {}). Leaving here ends the process and with it the queries, and
                # would report success.
                unanswered += 1
                if unanswered >= _FOREGROUND_MAX_UNANSWERED:
                    logger.error(
                        "Lost track of streaming pipeline '{}': its status was not available "
                        "{} times in a row.",
                        pipeline,
                        unanswered,
                    )
                    return ExitCode.EXECUTION_ERROR.value
                time.sleep(_FOREGROUND_POLL_SECONDS)
                continue
            unanswered = 0
            # A node waiting out its restart backoff has no query yet: not finished.
            if int(status.get("active_queries") or 0) == 0 and not status.get("restart_pending"):
                break
            table = reporter.tick(status)
            if table:
                print(table)
            time.sleep(_FOREGROUND_POLL_SECONDS)
    except KeyboardInterrupt as interrupt:
        logger.info("Stopping streaming pipeline '{}'...", pipeline)
        if executor.stop_streaming_pipeline(execution_id, graceful=True):
            logger.info("Streaming pipeline '{}' stopped.", pipeline)
            _print_closing_summary(executor, execution_id)
            return _stopped_code(executor, [execution_id], interrupt, pipeline)
        logger.error("Streaming pipeline '{}' did not stop cleanly.", pipeline)
        return ExitCode.EXECUTION_ERROR.value

    # Its queries have ended; the manager closes the execution (and seals the run's
    # certificate) on its next pass. Leaving before that left no certificate.
    executor.wait_for_streaming_done(execution_id, timeout=_FOREGROUND_CLOSE_SECONDS)
    final = executor.get_streaming_pipeline_status(execution_id)
    final = final if isinstance(final, dict) else {}
    if final:
        print(stream_view.render_final_summary(final))
    # A node that never started, or was skipped behind a failed one, is a failure
    # even though no query of it ever existed to fail.
    if (
        int(final.get("failed_queries") or 0)
        or final.get("failed_nodes")
        or final.get("skipped_nodes")
        or final.get("status") in ("failed", "error", "partial_failure")
    ):
        logger.error(
            "Streaming pipeline '{}' ended with failed queries (status: {}).",
            pipeline,
            final.get("status"),
        )
        return ExitCode.EXECUTION_ERROR.value
    logger.info("Streaming pipeline '{}' finished: every query ended.", pipeline)
    return ExitCode.SUCCESS.value


def run_streaming_pipeline_cli(
    config: Optional[Union[str, Path]],
    pipeline: str,
    mode: str = "async",
    model_version: Optional[str] = None,
    hyperparams: Optional[str] = None,
    transforms_modules: Optional[list] = None,
    env: str = "base",
) -> int:
    try:
        context = _load_streaming_context(config, env)
        executor = PipelineExecutor(context)
        if transforms_modules:
            executor.register_streaming_transforms(transforms_modules)
        parsed = json.loads(hyperparams) if hyperparams else None
        try:
            execution_id = executor.run_streaming_pipeline(
                pipeline_name=pipeline,
                mode=mode,
                model_version=model_version,
                hyperparams=parsed,
            )
        except KeyboardInterrupt as interrupt:
            # --mode sync waits inside the engine, before the execution id is back.
            return _stop_after_interrupt(executor, pipeline, interrupt)

        # `run_streaming_pipeline` returns once the startup work is queued, not
        # once anything is running. Reporting success on that id alone meant a
        # pipeline whose every node failed to start still exited 0, and no script
        # wrapping `ducta` could tell the two apart.
        startup = executor.wait_for_streaming_startup(execution_id, timeout=300.0)
        started, skipped, failed = (
            startup["started"],
            startup["skipped"],
            startup["failed"],
        )

        for node, reason in sorted(skipped.items()):
            logger.warning("Streaming node '{}' did not start: {}", node, reason)
        for node, reason in sorted(failed.items()):
            logger.error("Streaming node '{}' failed to start: {}", node, reason)

        if not started:
            logger.error(
                "Streaming pipeline '{}' started no queries (execution ID: {})",
                pipeline,
                execution_id,
            )
            return ExitCode.EXECUTION_ERROR.value

        if skipped or failed:
            logger.warning(
                "Streaming pipeline '{}' started {} of {} node(s)",
                pipeline,
                len(started),
                len(started) + len(skipped) + len(failed),
            )

        if mode == "sync":
            # The engine already waited for the queries to end.
            print(f"Streaming pipeline '{pipeline}' finished (execution ID: {execution_id})")
            return ExitCode.SUCCESS.value
        return _stay_in_foreground(executor, pipeline, execution_id, env)
    except json.JSONDecodeError as e:
        logger.error("Invalid hyperparams JSON: {}", e)
        return ExitCode.VALIDATION_ERROR.value
    except DuctaError as e:
        # A batch pipeline, an unknown one: the engine says why, with its own exit code.
        logger.error(e.message)
        return e.exit_code
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error("Error running streaming pipeline: {}", e)
        return ExitCode.GENERAL_ERROR.value


def plan_streaming_pipeline_cli(
    config: Optional[Union[str, Path]],
    pipeline: str,
    env: str = "base",
    transforms_modules: Optional[list] = None,
    format_type: str = "table",
) -> int:
    """`ducta stream plan`: what the stream would do and what would stop it. Starts no Spark."""
    try:
        context = _load_streaming_context(config, env)
        from ducta.stream.plan import plan_pipeline

        if pipeline not in (context.pipelines_config or {}):
            known = ", ".join(sorted(context.pipelines_config or {})) or "none"
            logger.error("Pipeline '{}' not found (pipelines: {})", pipeline, known)
            return ExitCode.VALIDATION_ERROR.value
        try:
            require_streaming_pipeline(context, pipeline)
        except DuctaError as e:
            logger.error(e.message)
            return e.exit_code
        plan = plan_pipeline(context, pipeline, extra_transform_modules=transforms_modules or [])
        if format_type == "json":
            print(json.dumps(plan.to_dict(), indent=2, default=str))
        else:
            print(stream_view.render_plan(plan))
        return ExitCode.VALIDATION_ERROR.value if plan.errors else ExitCode.SUCCESS.value
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error("Error planning streaming pipeline: {}", e)
        return ExitCode.GENERAL_ERROR.value


def reset_streaming_pipeline_cli(
    config: Optional[Union[str, Path]],
    pipeline: str,
    env: str = "base",
    nodes: Optional[list] = None,
    yes: bool = False,
    dry_run: bool = False,
) -> int:
    """`ducta stream reset`: remove stream nodes' checkpoints so they start from scratch.

    Shows what it removes and asks first (``--yes`` skips the question); refuses while
    a run of the pipeline is alive. Data, quarantine and journal are kept.
    """
    import sys

    from ducta.stream.reset import apply_reset, live_runs, reset_targets

    try:
        context = _load_streaming_context(config, env)
        if pipeline not in (context.pipelines_config or {}):
            known = ", ".join(sorted(context.pipelines_config or {})) or "none"
            logger.error("Pipeline '{}' not found (pipelines: {})", pipeline, known)
            return ExitCode.VALIDATION_ERROR.value
        try:
            require_streaming_pipeline(context, pipeline)
        except DuctaError as e:
            logger.error(e.message)
            return e.exit_code
        from ducta.stream.exceptions import StreamingError

        try:
            targets = reset_targets(context, pipeline, nodes or None)
        except StreamingError as e:
            logger.error(e.message)
            return ExitCode.VALIDATION_ERROR.value
        running = live_runs(context, pipeline)
        if running:
            logger.error(
                "Pipeline '{}' is running (run {}): stop it first (`ducta stream stop`), "
                "then reset",
                pipeline,
                ", ".join(running),
            )
            return ExitCode.VALIDATION_ERROR.value

        print(f"Resetting {len(targets)} stream node(s) of '{pipeline}' ({env}) removes:")
        for target in targets:
            print(f"  {target.node}")
            print(f"    checkpoint  {target.checkpoint}")
            if target.sink_log:
                print(f"    sink log    {target.sink_log}")
        print("Data, quarantine and the stream journal are kept; the next run reads its")
        print("source from the start (or from the source's startingOffsets/startingVersion).")
        if dry_run:
            return ExitCode.SUCCESS.value
        if not yes:
            if not sys.stdin.isatty():
                logger.error("Not a terminal: pass --yes to reset without the question")
                return ExitCode.VALIDATION_ERROR.value
            answer = input("Reset? [y/N]: ").strip().lower()
            if answer not in ("y", "yes"):
                print("Nothing was removed.")
                return ExitCode.SUCCESS.value

        result = apply_reset(targets)
        for path in result.removed:
            print(f"  removed  {path}")
        for path in result.missing:
            print(f"  absent   {path}")
        for path in result.manual:
            print(f"  cloud    {path} (delete it yourself)")
        for problem in result.refused:
            logger.error("Not removed: {}", problem)
        return ExitCode.SUCCESS.value if result.ok else ExitCode.VALIDATION_ERROR.value
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error("Error resetting streaming pipeline: {}", e)
        return ExitCode.GENERAL_ERROR.value


def get_streaming_pipeline_status_cli(
    config: Optional[Union[str, Path]],
    execution_id: Optional[str] = None,
    format_type: str = "table",
    env: str = "base",
) -> int:
    try:
        context = _load_streaming_context(config, env)
        from ducta.console.ux.formatters import PipelineStatusFormatter

        executor = PipelineExecutor(context)

        if execution_id:
            status_info = executor.get_streaming_pipeline_status(execution_id)
            if not status_info:
                logger.error("Pipeline with execution_id '{}' not found", execution_id)
                logger.info(_OTHER_PROCESS_HINT)
                return ExitCode.VALIDATION_ERROR.value
            if format_type == "json":
                print(json.dumps(status_info, indent=2, default=str))
            else:
                PipelineStatusFormatter.format_single_pipeline(status_info)
        else:
            status_list = executor.list_streaming_pipelines()
            if not status_list and format_type != "json":
                logger.info("No streaming pipeline runs in this process. {}", _OTHER_PROCESS_HINT)
                return ExitCode.SUCCESS.value
            if format_type == "json":
                print(json.dumps(status_list, indent=2, default=str))
            else:
                PipelineStatusFormatter.format_multiple_pipelines(status_list)

        return ExitCode.SUCCESS.value
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error("Error fetching status: {}", e)
        return ExitCode.GENERAL_ERROR.value


def stop_streaming_pipeline_cli(
    config: Optional[Union[str, Path]],
    execution_id: str,
    timeout: int = 60,
    env: str = "base",
) -> int:
    try:
        context = _load_streaming_context(config, env)
        executor = PipelineExecutor(context)
        graceful = not (timeout > 0 and timeout < 5)
        # --timeout used to be validated and printed but never reached the
        # engine, which always waited its own 30 seconds.
        if executor.stop_streaming_pipeline(
            execution_id, graceful=graceful, timeout_seconds=float(timeout)
        ):
            logger.info(
                "Pipeline '{}' stopped{}.",
                execution_id,
                "" if graceful else " (immediately, without waiting for the current batch)",
            )
            return ExitCode.SUCCESS.value
        if not executor.get_streaming_pipeline_status(execution_id):
            logger.error("No streaming pipeline '{}' in this process.", execution_id)
            logger.info(_OTHER_PROCESS_HINT)
            return ExitCode.VALIDATION_ERROR.value
        logger.error("Pipeline '{}' did not stop within {}s.", execution_id, timeout)
        return ExitCode.EXECUTION_ERROR.value
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error("Error stopping pipeline: {}", e)
        return ExitCode.GENERAL_ERROR.value
