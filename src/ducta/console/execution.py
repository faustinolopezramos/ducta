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
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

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
            # The reason starts "skipped: …" (see the coordinator): not twice.
            text = str(reason).removeprefix("skipped: ")
            logger.warning("Node '{}' was skipped: {}", node_name, text)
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

    def initialize(self, env: str, quiet: bool = False) -> Context:
        """The project's Context for *env*. *quiet*: no banner and no "Loaded project"
        line, for a command whose whole output is a listing (``ducta list``)."""
        if quiet:
            logger.disable("ducta.setting.project.loader")
            try:
                return self._load(env)
            finally:
                logger.enable("ducta.setting.project.loader")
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
        return self._load(env)

    def _load(self, env: str) -> Context:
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
    """The project for a streaming command: --config (or --base-path) names ducta.yaml
    (or any file in the project), or is omitted inside the project.

    The project folder goes on ``sys.path``, as ``ducta start`` does, so its transform
    modules (``pipelines.transforms``) import when the command runs from elsewhere."""
    start = Path(config) if config else Path.cwd()
    if start.is_file():
        start = start.parent
    manager = ConfigManager(str(start))
    context = ContextInitializer(manager).initialize(env or "base")
    root = manager.project_root
    if root is not None and str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return context


#: How a running stream is stopped: in the process that runs it (its queries live there).
_STOP_HINT = (
    "Stop a running stream with Ctrl+C in the terminal that runs it (or SIGTERM to its "
    "pid). One started from the web app (`ducta-server ui`): stop it there."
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


def _fail_on_error(executor: PipelineExecutor) -> bool:
    """``settings.fail_on_error`` (default true) of the project the stream runs."""
    gs = getattr(getattr(executor, "context", None), "global_config", None) or {}
    value = gs.get("fail_on_error", True) if isinstance(gs, dict) else True
    return value is not False


def _stop_after_node_failure(
    executor: PipelineExecutor, pipeline: str, execution_id: str, failed: Dict[str, str]
) -> int:
    """A node failed for good and ``fail_on_error`` is on: stop the rest, exit 4.

    The other nodes used to carry on (ingesting into a bronze nobody cleaned) until
    someone pressed Ctrl+C: under a scheduler or in a container, nobody would.
    """
    for node, reason in sorted(failed.items()):
        logger.error("Streaming node '{}' failed: {}", node, reason)
    logger.error(
        "Stopping streaming pipeline '{}': {} node(s) failed and settings.fail_on_error is "
        "true (set it to false to keep the other nodes running).",
        pipeline,
        len(failed),
    )
    if not executor.stop_streaming_pipeline(execution_id, graceful=True):
        logger.error("Streaming pipeline '{}' did not stop cleanly.", pipeline)
    _print_closing_summary(executor, execution_id)
    return ExitCode.EXECUTION_ERROR.value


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
            failed = _failed_stream_nodes(status)
            if failed and _fail_on_error(executor):
                return _stop_after_node_failure(executor, pipeline, execution_id, failed)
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
                "Pipeline '{}' is running (run {}): stop it first (Ctrl+C or SIGTERM where it "
                "runs), then reset",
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


def _stream_pipeline_names(context: Context) -> List[str]:
    """The project's streaming and hybrid pipelines."""
    pipelines = getattr(context, "pipelines_config", None) or {}
    names = []
    for name, cfg in pipelines.items():
        kind = (cfg or {}).get("type") if isinstance(cfg, dict) else getattr(cfg, "type", None)
        if str(getattr(kind, "value", kind) or "").lower() in ("streaming", "hybrid"):
            names.append(str(name))
    return sorted(names)


def get_streaming_pipeline_status_cli(
    config: Optional[Union[str, Path]],
    execution_id: Optional[str] = None,
    format_type: str = "table",
    env: str = "base",
    pipeline: Optional[str] = None,
    limit: int = 5,
) -> int:
    """The streams of this project, read from their on-disk journal: no Spark.

    A stream runs in the process that started it, so asking an engine in a new
    process ("ducta stream status") never saw it. Every run writes
    ``.ducta/streams/<pipeline>/<run>/run.json`` and its batches instead, and a
    run whose process is gone reads as ``interrupted``.
    """
    try:
        from ducta.stream import journal

        context = _load_streaming_context(config, env)
        base = journal.journal_base(context)
        if pipeline:
            names = [pipeline]
        else:
            names = _stream_pipeline_names(context)
        runs: List[Dict[str, Any]] = []
        for name in names:
            found = list(journal.iter_runs(base, name)) if base else []
            if execution_id:
                found = [
                    r
                    for r in found
                    if str(r.get("execution_id") or "").startswith(execution_id)
                    or str(r.get("run_id") or "").startswith(execution_id)
                ]
            for run in found[: max(1, limit)]:
                run["node_totals"] = journal.summarize(Path(str(run["journal_dir"])))
                runs.append(run)
        if format_type == "json":
            print(json.dumps(runs, indent=2, default=str))
            return ExitCode.SUCCESS.value
        if not runs:
            what = f"'{pipeline}'" if pipeline else "this project"
            logger.info("No streaming runs recorded for {} in {}.", what, env)
            return ExitCode.SUCCESS.value
        print(stream_view.render_journal_runs(runs))
        if any(r.get("status") == "running" for r in runs):
            print(f"\n{_STOP_HINT}")
        return ExitCode.SUCCESS.value
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error("Error fetching status: {}", e)
        return ExitCode.GENERAL_ERROR.value
