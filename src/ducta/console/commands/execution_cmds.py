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
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from ducta.console import execution
from ducta.console.config import ConfigManager
from ducta.console.core import CLIConfig, ExitCode


def _sweep_runs_command(sweep_id: str, pipeline: Optional[str], env: Optional[str]) -> str:
    """The command that lists the runs of one sweep or search."""
    return f"ducta experiment runs {pipeline or '<experiment>'} --sweep {sweep_id}" + (
        f" -e {env}" if env else ""
    )


def _trial_outcome(future, payload: Dict[str, Any]) -> Dict[str, Any]:
    """A worker's answer, or a failed trial when the worker process died."""
    try:
        outcome: Dict[str, Any] = future.result()
        return outcome
    except Exception as e:  # noqa: BLE001 — a dead worker is one failed trial
        return {
            "index": payload["trial_index"],
            "params": payload["params"],
            "metrics": {},
            "gate_blocked": [],
            "failed": True,
            "reason": f"worker process died: {type(e).__name__}: {e}",
        }


class ExecutionCommands:
    """Pipeline execution commands (ducta start).

    ``config`` and ``config_manager`` are populated by the entry points
    (:meth:`handle_start` and friends) before anything else runs, and every
    method below assumes that. They were plain ``Optional`` attributes, which
    meant ~100 accesses that a type checker could only read as "might be None"
    — so the one place where it genuinely might be got no more attention than
    the ninety-nine where it could not. Exposing them through properties that
    raise states the invariant once and turns a violation into a named error
    instead of ``AttributeError: 'NoneType' object has no attribute 'pipeline'``.
    """

    def __init__(self):
        self._config: Optional[CLIConfig] = None
        self._config_manager: Optional[ConfigManager] = None

    @property
    def config(self) -> CLIConfig:
        if self._config is None:
            raise RuntimeError(
                "ExecutionCommands.config read before it was parsed — call "
                "handle_start() (or another entry point) first."
            )
        return self._config

    @config.setter
    def config(self, value: CLIConfig) -> None:
        self._config = value

    @property
    def config_manager(self) -> ConfigManager:
        if self._config_manager is None:
            raise RuntimeError(
                "ExecutionCommands.config_manager read before it was built — call "
                "handle_start() (or another entry point) first."
            )
        return self._config_manager

    @config_manager.setter
    def config_manager(self, value: ConfigManager) -> None:
        self._config_manager = value

    def handle_start(self, parsed_args) -> int:
        chain_flags = [
            flag
            for flag, attr in (
                ("--only", "only"),
                ("--reuse-upstream", "reuse_upstream"),
                ("--rerun-all", "rerun_all"),
            )
            if getattr(parsed_args, attr, False)
        ]
        if len(chain_flags) > 1:
            logger.error("{} are mutually exclusive", " and ".join(chain_flags))
            return ExitCode.VALIDATION_ERROR.value
        if getattr(parsed_args, "node", None) and chain_flags:
            logger.warning(
                "{} has no effect with --node: it runs that node only, "
                "the pipelines before it are not run",
                chain_flags[0],
            )

        self.config = self._parse_config(parsed_args)

        self.config_manager = ConfigManager(
            base_path=getattr(parsed_args, "base_path", self.config.base_path),
        )
        # After the project is found: a header for a run that cannot start
        # (no project here) only delayed the error that says so.
        self._try_print_header()
        self.config_manager.change_to_config_directory()
        context_init = execution.ContextInitializer(self.config_manager)

        if self.config.validate_only:
            return self._handle_validate_only(context_init)
        if self.config.sanity_only:
            return self._handle_sanity_only(context_init)
        if self.config.dry_run:
            return self._handle_dry_run(context_init)
        return self._execute_pipeline(context_init)

    @staticmethod
    def _resolve_sweep_parallel(parsed_args) -> int:
        """Cap --sweep-parallel at the number of available CPU cores."""
        import os

        requested = max(1, int(getattr(parsed_args, "sweep_parallel", 1) or 1))
        cpu_count = os.cpu_count() or 1
        if requested > cpu_count:
            logger.warning(
                "--sweep-parallel {} exceeds the {} logical core(s) available; "
                "workers would contend for CPU. Capping at {}.",
                requested,
                cpu_count,
                cpu_count,
            )
            return cpu_count
        return requested

    def _parse_config(self, parsed_args) -> CLIConfig:
        return CLIConfig(
            env=getattr(parsed_args, "env", ""),
            pipeline=getattr(parsed_args, "pipeline", ""),
            node=getattr(parsed_args, "node", None),
            start_date=getattr(parsed_args, "start_date", None),
            end_date=getattr(parsed_args, "end_date", None),
            base_path=(
                Path(parsed_args.base_path) if getattr(parsed_args, "base_path", None) else None
            ),
            list_pipelines=getattr(parsed_args, "list_pipelines", False),
            pipeline_info=getattr(parsed_args, "pipeline_info", None),
            log_level=getattr(parsed_args, "log_level", "INFO"),
            log_file=Path(parsed_args.log_file) if getattr(parsed_args, "log_file", None) else None,
            validate_only=getattr(parsed_args, "validate_only", False),
            dry_run=getattr(parsed_args, "dry_run", False),
            sanity_only=getattr(parsed_args, "sanity_only", False),
            verbose=getattr(parsed_args, "verbose", False),
            quiet=getattr(parsed_args, "quiet", False),
            model_version=getattr(parsed_args, "model_version", None),
            hyperparams=getattr(parsed_args, "hyperparams", None),
            # Resolved now: the command moves to the project root before reading it.
            sweep=(
                str(Path(parsed_args.sweep).expanduser().resolve())
                if getattr(parsed_args, "sweep", None)
                else None
            ),
            search=getattr(parsed_args, "search", False),
            search_metric=getattr(parsed_args, "search_metric", None),
            search_trials=getattr(parsed_args, "search_trials", None),
            sweep_reuse_upstream=not getattr(parsed_args, "no_sweep_reuse", False),
            sweep_parallel=self._resolve_sweep_parallel(parsed_args),
            max_sweep_size=int(getattr(parsed_args, "max_sweep_size", None) or 50),
            execution_mode=getattr(parsed_args, "mode", None) or "async",
            output_path=(
                Path(parsed_args.output_path) if getattr(parsed_args, "output_path", None) else None
            ),
            reuse_upstream=getattr(parsed_args, "reuse_upstream", False),
            rerun_all=getattr(parsed_args, "rerun_all", False),
            only=getattr(parsed_args, "only", False),
        )

    def _try_print_header(self) -> None:
        try:
            from ducta.console.ux import view

            if view.is_compact():
                view.print_header(
                    self.config.pipeline,
                    self.config.env,
                    self.config_manager.project_root,
                    start_date=self.config.start_date,
                    end_date=self.config.end_date,
                    node=self.config.node,
                )
                return
            from ducta.console.ux.rich_logger import print_execution_header

            print_execution_header(
                pipeline=self.config.pipeline,
                env=self.config.env,
                start_date=self.config.start_date,
                end_date=self.config.end_date,
                node=self.config.node,
            )
        except Exception:  # noqa: BLE001 — ignored: the CLI reports it instead of a traceback
            pass

    def _run_sanity_checks(self, context, pipeline_name: str) -> int:
        """Run preflight sanity checks for *pipeline_name* and report the
        result. Shared by the layered and non-layered ``--sanity-only`` paths,
        which differ only in what wraps this call (pre-checks, traceback
        logging), not in how the checks themselves are run or reported."""
        from ducta.check.engine import QualityReporter, SanityPhaseRunner

        runner = SanityPhaseRunner(fail_fast=False)
        reports = runner.run_preflight_checks(
            {"nodes": context.nodes_config}, context, pipeline_name=pipeline_name
        )
        QualityReporter().render_pipeline_summary(reports, show_details=True)
        if all(r.passed for r in reports.values()):
            logger.success("All sanity checks passed!")
            return ExitCode.SUCCESS.value
        failed = sum(1 for r in reports.values() if not r.passed)
        logger.error("{} node(s) failed sanity checks", failed)
        return ExitCode.VALIDATION_ERROR.value

    def _report_dry_run(self, pipeline_info: dict, header: str) -> None:
        """Log the dry-run summary for *pipeline_info* under *header*. Shared
        by the layered and non-layered dry-run paths, which differ only in
        how ``pipeline_info`` was obtained and in the header text."""
        pipeline_nodes = pipeline_info.get("nodes", [])
        logger.info(header)
        logger.info("  Nodes: {}", ", ".join(pipeline_nodes) if pipeline_nodes else "None")
        if self.config.node:
            if pipeline_nodes and self.config.node not in pipeline_nodes:
                logger.warning(
                    "Node '{}' is not part of pipeline '{}'", self.config.node, self.config.pipeline
                )
            else:
                logger.info("  Single node execution: {}", self.config.node)
        if self.config.start_date:
            logger.info("  Start date: {}", self.config.start_date)
        if self.config.end_date:
            logger.info("  End date: {}", self.config.end_date)
        logger.success("DRY-RUN completed successfully — no actual execution performed")

    def _report_dry_run_chain(self, exec_obj) -> None:
        """What ``ducta start`` would run with these options: the chain, what it reuses."""
        try:
            plan = exec_obj.plan_pipeline_chain(
                self.config.pipeline,
                self.config.node,
                self.config.start_date,
                self.config.end_date,
                reuse_upstream=self.config.reuse_upstream,
                rerun_all=self.config.rerun_all,
                only=self.config.only,
            )
        except Exception as e:  # noqa: BLE001 — logged: the dry run still reports the rest
            logger.warning("Could not work out the pipeline chain: {}", e)
            return
        if self.config.node:
            logger.info(
                "  Would run: node '{}' only (--node); the pipelines before it are not run",
                self.config.node,
            )
            return
        if self.config.only:
            logger.info(
                "  Would run: '{}' only (--only); the pipelines before it are not run",
                self.config.pipeline,
            )
            return
        logger.info("  Would run: {}", " → ".join(name for name, action in plan if action == "run"))
        reused = [name for name, action in plan if action == "reuse"]
        if reused:
            logger.info("  Reused (up to date): {}", ", ".join(reused))

    def _handle_validate_only(self, context_init) -> int:
        """``--validate-only``: check the configuration without executing it.

        This used to build the ``Context`` and stop — schema validation only —
        then report "Configuration validation successful". It accepted
        ``--pipeline`` and never looked at it, so everything preflight exists to
        catch (a check name that is not registered, a node function that cannot
        be imported, an output key missing from the catalog, a dependency cycle,
        a gate behavior that silently falls back) passed this command and failed
        the run. A pre-run check that cannot fail is worse than none: it is the
        one people put in CI.
        """
        logger.info("Validating configuration...")
        context = context_init.initialize(self.config.env)

        report = self._run_preflight_report(context)
        if report is not None and not report.ok:
            for warning in report.warnings:
                logger.warning("Preflight: {}", warning)
            for error in report.errors:
                logger.error("Preflight: {}", error)
            logger.error("Configuration validation failed: {} error(s)", len(report.errors))
            return ExitCode.VALIDATION_ERROR.value
        if report is not None:
            for warning in report.warnings:
                logger.warning("Preflight: {}", warning)

        logger.success("Configuration validation successful")
        logger.info("Execution Summary:")
        logger.info("  Environment: {}", context.env if hasattr(context, "env") else "base")
        logger.info("  Pipelines available: {}", len(getattr(context, "pipelines", {})))
        logger.info("  Nodes configured: {}", len(getattr(context, "nodes_config", {})))
        return ExitCode.SUCCESS.value

    def _run_preflight_report(self, context):
        """Preflight for the named pipeline, or every pipeline when none is named.

        Returns a single merged report, or ``None`` when preflight itself could
        not run — a broken checker must not turn a valid config into a failure.
        """
        from ducta.core.preflight import (
            PreflightReport,
            validate_all_pipelines,
            validate_pipeline,
        )

        try:
            if self.config.pipeline:
                return validate_pipeline(context, self.config.pipeline)

            merged = PreflightReport(pipeline_name="*")
            for name, report in sorted(validate_all_pipelines(context).items()):
                merged.errors.extend(f"[{name}] {e}" for e in report.errors)
                merged.warnings.extend(f"[{name}] {w}" for w in report.warnings)
            return merged
        except Exception as e:  # noqa: BLE001 — never fail a valid config on a checker bug
            logger.warning(
                "Preflight validation could not run and was skipped: {}. "
                "The configuration was still checked against its schema.",
                e,
            )
            return None

    def _handle_sanity_only(self, context_init) -> int:
        logger.info("Running sanity checks on pipeline '{}'...", self.config.pipeline)
        context = context_init.initialize(self.config.env)
        try:
            pipeline_config = context.pipelines.get(self.config.pipeline)
            if not pipeline_config:
                logger.error("Pipeline '{}' not found", self.config.pipeline)
                return ExitCode.VALIDATION_ERROR.value
            return self._run_sanity_checks(context, self.config.pipeline)
        except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
            logger.error("Sanity check error: {}", e)
            if self.config.verbose:
                logger.exception("Full traceback:")
            return ExitCode.GENERAL_ERROR.value

    @staticmethod
    def _spark_missing(context: Any) -> bool:
        """Say once, before anything runs, that this project needs PySpark and it is not here.

        The run used to start, fail on the first read, write a "failed" certificate and
        print the same "PySpark is not installed" four times."""
        from ducta.console.commands.config_cmds import _uses_spark
        from ducta.runtime_check import _version

        if str(getattr(context, "execution_mode", "")).lower() != "local" or _version("pyspark"):
            return False
        if not _uses_spark(context, getattr(context, "global_config", None) or {}):
            return False
        logger.error(
            "PySpark is not installed, and this project runs on Spark: "
            "pip install 'ducta[spark]'. Nothing was run."
        )
        return True

    def _serving_model_missing(self, exec_obj) -> bool:
        """Say before Spark starts that a model this run scores with is not in the registry.

        ``check`` already warned, but ``start`` started Spark, read and checked the
        input, then failed and printed the error three times. Not when an earlier
        pipeline of the chain runs first: it may be the one that registers the model.
        """
        pipeline = self.config.pipeline
        try:
            from ducta.core.preflight import missing_serving_models

            steps = exec_obj.plan_pipeline_chain(
                pipeline,
                node_name=self.config.node,
                start_date=self.config.start_date,
                end_date=self.config.end_date,
                only=bool(getattr(self.config, "only", False)),
            )
            if any(name != pipeline and action == "run" for name, action in steps):
                return False
            nodes = (
                [self.config.node]
                if self.config.node
                else list(exec_obj.get_pipeline_info(pipeline).get("nodes") or [])
            )
            missing = missing_serving_models(exec_obj.context, nodes)
        except Exception as e:  # noqa: BLE001 — the run itself reports a missing model
            logger.debug("Could not check the serving models before the run: {}", e)
            return False
        if not missing:
            return False
        for problem in missing:
            logger.error(problem)
        retrain = (
            (getattr(exec_obj.context, "pipelines_config", None) or {}).get(pipeline) or {}
        ).get("retrain") or {}
        trainer = retrain.get("run") if isinstance(retrain, dict) else None
        env = getattr(self.config, "env", None)
        if trainer:
            logger.info(
                "  train it first: ducta start{} -p {}", f" -e {env}" if env else "", trainer
            )
        logger.error("Nothing was run.")
        return True

    def _node_is_known(self, exec_obj) -> bool:
        """``--node`` names a node the project defines; say so and which, when not.

        A node of another pipeline still runs (the engine finds it in the
        project), so that is only a warning. A name the project does not
        define at all used to get the same warning, then start the run and
        fail inside it with "Unknown Error in node".
        """
        node, pipeline = self.config.node, self.config.pipeline
        pipeline_nodes = exec_obj.get_pipeline_info(pipeline).get("nodes", [])
        if not pipeline_nodes or node in pipeline_nodes:
            return True
        known = getattr(exec_obj.context, "nodes_config", None) or {}
        if node in known:
            logger.warning("Node '{}' is not part of pipeline '{}'", node, pipeline)
            return True
        import difflib

        close = difflib.get_close_matches(node, pipeline_nodes, n=1)
        hint = f" Did you mean '{close[0]}'?" if close else ""
        logger.error("Node '{}' does not exist.{}", node, hint)
        logger.info("Nodes of '{}': {}", pipeline, ", ".join(pipeline_nodes))
        return False

    def _handle_dry_run(self, context_init) -> int:
        logger.info("DRY-RUN MODE: Pipeline will not be executed, only validated and logged")
        context = context_init.initialize(self.config.env)
        from ducta.core import PipelineExecutor

        exec_obj = PipelineExecutor(context)
        if not exec_obj.validate_pipeline(self.config.pipeline):
            available = exec_obj.list_pipelines()
            logger.error("Pipeline '{}' not found", self.config.pipeline)
            if available:
                logger.info("Available: {}", ", ".join(available))
            else:
                logger.info("No pipelines are defined in this configuration")
            return ExitCode.VALIDATION_ERROR.value
        if self.config.node and not self._node_is_known(exec_obj):
            return ExitCode.VALIDATION_ERROR.value
        try:
            pipeline_info = exec_obj.get_pipeline_info(self.config.pipeline)
            self._report_dry_run(
                pipeline_info, f"DRY-RUN: Pipeline '{self.config.pipeline}' configuration"
            )
            self._report_dry_run_chain(exec_obj)
            return ExitCode.SUCCESS.value
        except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
            logger.error("Dry-run error: {}", e)
            if self.config.verbose:
                logger.exception("Full traceback:")
            return ExitCode.GENERAL_ERROR.value

    def _execute_pipeline(self, context_init) -> int:
        context = context_init.initialize(self.config.env)
        from ducta.core import PipelineExecutor

        exec_obj = PipelineExecutor(context)

        if not exec_obj.validate_pipeline(self.config.pipeline):
            available = exec_obj.list_pipelines()
            logger.error("Pipeline '{}' not found", self.config.pipeline)
            if available:
                logger.info("Available: {}", ", ".join(available))
            else:
                logger.info("No pipelines are defined in this configuration")
            return ExitCode.VALIDATION_ERROR.value

        if self.config.node and not self._node_is_known(exec_obj):
            return ExitCode.VALIDATION_ERROR.value

        if self._spark_missing(context):
            return ExitCode.CONFIGURATION_ERROR.value

        if self._serving_model_missing(exec_obj):
            return ExitCode.CONFIGURATION_ERROR.value

        base_hyperparams: Optional[Dict[str, Any]] = None
        if self.config.hyperparams:
            try:
                base_hyperparams = json.loads(self.config.hyperparams)
            except json.JSONDecodeError as e:
                logger.error("Invalid hyperparams JSON: {}", e)
                return ExitCode.VALIDATION_ERROR.value

        if self.config.search:
            return self._execute_search(exec_obj, base_hyperparams)

        if self.config.sweep:
            return self._execute_sweep(exec_obj, base_hyperparams, self.config.sweep)

        import time

        from ducta.console.ux import view

        all_nodes = exec_obj.get_pipeline_info(self.config.pipeline).get("nodes", []) or []
        view.reset_run(all_nodes, self._output_names(exec_obj, all_nodes))
        started = time.monotonic()
        try:
            result = exec_obj.run_pipeline_chain(
                pipeline_name=self.config.pipeline,
                node_name=self.config.node,
                start_date=self.config.start_date,
                end_date=self.config.end_date,
                model_version=self.config.model_version,
                hyperparams=base_hyperparams,
                execution_mode=self.config.execution_mode,
                reuse_upstream=self.config.reuse_upstream,
                rerun_all=self.config.rerun_all,
                only=self.config.only,
            )
        except Exception as e:
            if not view.is_compact():
                raise
            return self._report_run_failure(e, all_nodes)

        from ducta.console.execution import _stay_in_foreground, report_run_outcome
        from ducta.core.results import RunStatus

        if result.status is RunStatus.RUNNING and result.streaming_execution_ids:
            # A streaming pipeline started in async mode: its queries run in this
            # process, so returning now would end them before they wrote anything.
            return _stay_in_foreground(
                exec_obj, self.config.pipeline, result.streaming_execution_ids[0], self.config.env
            )
        streams_code = ExitCode.SUCCESS.value
        for execution_id in result.streaming_execution_ids:
            # A hybrid run: the batch phase is done, but its stream phase runs in this
            # process too. Returning killed it before its first micro-batch (a
            # `trigger: available_now` stream wrote nothing, or part of its input).
            code = _stay_in_foreground(
                exec_obj, self.config.pipeline, execution_id, self.config.env
            )
            streams_code = streams_code or code
        if exec_obj.open_stream_runs():
            # The process ends here, and the queries with it: a run still waiting for
            # its stream is stopped now, which seals its certificate. Left open, it
            # ended with no certificate at all.
            for execution_id in result.streaming_execution_ids:
                exec_obj.stop_streaming_pipeline(execution_id, graceful=True)
        sys.stdout.flush()  # the stream's tables (print) before the run's summary
        if streams_code:
            # The batch phase succeeded, the stream phase did not: the run did not.
            # Its summary below used to say "EXECUTION COMPLETED ... successfully".
            logger.error(
                "Pipeline '{}' did not complete: its stream phase ended with exit code {}.",
                self.config.pipeline,
                streams_code,
            )
            return streams_code
        outcome = report_run_outcome(
            result, pipeline=self.config.pipeline, elapsed=time.monotonic() - started
        )
        if result.skipped and (self.config.node or self.config.only):
            self._hint_missing_writers(exec_obj.context, result.skipped)
        return streams_code or outcome

    def _hint_missing_writers(self, context: Any, skipped: Dict[str, str]) -> None:
        """Say who writes what a ``--node``/``--only`` run found missing.

        Those runs do not run what comes before, so an input nobody wrote yet
        skips the node; the skip reason names the input, not how to get it."""
        from ducta.setting.dependency_inference import dataset_writers, extract_input_keys

        nodes_config = getattr(context, "nodes_config", None) or {}
        writers = dataset_writers(getattr(context, "pipelines_config", None) or {}, nodes_config)
        flag = f"--node {self.config.node}" if self.config.node else "--only"
        for node, reason in skipped.items():
            inputs = extract_input_keys(nodes_config.get(node) or {}, node=node)
            missing = [key for key in inputs if key in str(reason)] or inputs
            for key in missing:
                for pipeline, writer in writers.get(key, []):
                    if writer == node:
                        continue
                    if pipeline == self.config.pipeline:
                        run = f"ducta start -p {pipeline} -n {writer}"
                    else:
                        run = f"ducta start -p {pipeline}"
                    logger.info(
                        "'{}' reads '{}', written by node '{}' of pipeline '{}': "
                        "run `{}` first, or drop {}.",
                        node,
                        key,
                        writer,
                        pipeline,
                        run,
                        flag,
                    )

    @staticmethod
    def _output_names(exec_obj, nodes: List[str]) -> List[str]:
        """Every dataset the pipeline's nodes write (for the compact view's columns)."""
        configs = getattr(exec_obj.context, "nodes_config", None) or {}
        names: List[str] = []
        for node in nodes:
            outputs = (configs.get(node) or {}).get("output") or []
            names += [outputs] if isinstance(outputs, str) else [str(o) for o in outputs]
        return names

    def _report_run_failure(self, error: Exception, all_nodes: List[str]) -> int:
        """The compact view of a run that raised: one block, then the exit code."""
        from ducta.console.cli import _report_error
        from ducta.console.ux import view

        logger.bind(console=False).opt(exception=error).error("Run failed: {}", error)
        failed_nodes = getattr(error, "failed_nodes", None)
        if failed_nodes or view.nodes_seen()[1]:
            project = self.config_manager.project_root
            log_file = None
            if project is not None:
                log_file = self.config.log_file or (project / "logs" / "ducta.log")
            view.print_run_failure(
                error,
                pipeline=self.config.pipeline,
                env=self.config.env,
                project=project,
                all_nodes=all_nodes,
                log_file=str(log_file) if log_file else None,
            )
        else:
            # Not a node's failure (a lock, a configuration problem): say it plainly.
            _report_error(str(error), list(getattr(error, "hints", None) or []))
        return int(getattr(error, "exit_code", ExitCode.EXECUTION_ERROR.value))

    def _execute_sweep(self, exec_obj, base_hyperparams, sweep_file: str) -> int:
        from ducta.core.sweep import SweepError, expand_sweep, load_sweep_spec, new_sweep_id

        try:
            spec = load_sweep_spec(sweep_file)
            combos = expand_sweep(spec, max_runs=self.config.max_sweep_size)
        except SweepError as e:
            logger.error("Invalid sweep spec: {}", e)
            return ExitCode.VALIDATION_ERROR.value

        ranking = self._sweep_ranking(exec_obj)
        if isinstance(ranking, str):
            logger.error(ranking)
            return ExitCode.VALIDATION_ERROR.value

        self._warn_if_sweep_without_validation_split(exec_obj)
        sweep_id = new_sweep_id()
        logger.info(
            "Starting sweep {} on pipeline '{}': {} run(s)",
            sweep_id,
            self.config.pipeline,
            len(combos),
        )

        if self.config.sweep_parallel > 1:
            self._warn_if_parallel_spark(exec_obj, self.config.sweep_parallel)
            trials = []
            for index, combo in enumerate(combos, start=1):
                hyperparams = self._build_trial_hyperparams(
                    base_hyperparams, combo, sweep_id, index
                )
                trials.append({"index": index, "params": combo, "hyperparams": hyperparams})

            if self.config.sweep_reuse_upstream:
                logger.info(
                    "--sweep-parallel does not use --no-sweep-reuse's chain-level "
                    "upstream reuse (reuse_upstream on run_pipeline_chain) — trial 1 "
                    "still materializes a shared prefix that trials 2..N can read "
                    "missing inputs from, but nothing here skips re-running a node."
                )
            outcomes = self._run_trials_parallel(
                exec_obj, trials, sweep_id, self.config.sweep_parallel
            )
            if outcomes is not None:
                failures = 0
                for outcome in outcomes:
                    if outcome["failed"]:
                        failures += 1
                        logger.error(
                            "Sweep run {}/{} failed: {}",
                            outcome["index"],
                            len(combos),
                            outcome["reason"],
                        )
                    else:
                        logger.info(
                            "Sweep run {}/{} done: {}",
                            outcome["index"],
                            len(combos),
                            outcome["metrics"] or "no metrics logged",
                        )
                return self._report_sweep_result(
                    sweep_id,
                    len(combos),
                    failures,
                    self.config.pipeline,
                    getattr(self.config, "env", None),
                )

        failures = 0
        scored: List[Tuple[int, Dict[str, Any], Dict[str, float]]] = []
        for index, combo in enumerate(combos, start=1):
            hyperparams = self._build_trial_hyperparams(base_hyperparams, combo, sweep_id, index)
            logger.info("Sweep run {}/{}: {}", index, len(combos), combo)
            try:
                run = self._run_trial(exec_obj, hyperparams, trial_index=index)
                if run.gate_blocked:
                    failures += 1
                    logger.error(
                        "Sweep run {}/{} was blocked by a quality gate: {}",
                        index,
                        len(combos),
                        ", ".join(sorted(run.gate_blocked)),
                    )
                else:
                    scored.append((index, combo, dict(getattr(run, "metrics", None) or {})))
            except Exception as e:  # noqa: BLE001 — falls back: the CLI reports it instead of a traceback
                failures += 1
                logger.error("Sweep run {}/{} failed: {}", index, len(combos), e)

        self._report_best_trial(scored, *ranking)
        return self._report_sweep_result(
            sweep_id,
            len(combos),
            failures,
            self.config.pipeline,
            getattr(self.config, "env", None),
        )

    def _sweep_ranking(self, exec_obj) -> Any:
        """``(metric, direction)`` to rank the sweep's runs by — ``(None, None)`` when no
        metric is named — or the message saying why it cannot be ranked.

        Decided before any run starts. The direction is never assumed: a search file
        without ``objective`` used to rank as "minimize", so a sweep ranked by val_auc
        named its worst run as the best.
        """
        hp_config = None
        try:
            hp_config = self._resolve_hyperparams_config(exec_obj)
        except Exception as e:  # noqa: BLE001 — no search file: only --search-metric ranks
            logger.debug("No hyperparams_config to rank the sweep with: {}", e)
        objective = (getattr(hp_config, "objective", None) or {}) if hp_config else {}
        metric = self.config.search_metric or (objective.get("metric") or None)
        if not metric:
            return None, None
        direction = getattr(hp_config, "direction", None) if hp_config else None
        if direction is None:
            return (
                f"The sweep would rank its runs by '{metric}', but nothing says whether a "
                f"higher {metric} is better: set objective: {{metric: {metric}, type: "
                "maximize | minimize} in the pipeline's hyperparams_config, or run the "
                "sweep without --search-metric (no run is then named the best)"
            )
        return metric, direction

    def _report_best_trial(
        self,
        scored: List[Tuple[int, Dict[str, Any], Dict[str, float]]],
        metric: Optional[str],
        direction: Optional[str],
    ) -> None:
        """Name the sweep's best run, on --search-metric or hyperparams_config's objective.

        It used to end with "compare runs in the experiment tracker": the one answer a
        sweep is for was left to the reader. Read the way --search reads a trial's
        score (``val_<metric>`` first, then the bare name).
        """
        from ducta.core.sweep import _score_keys

        if not metric:
            if scored:
                logger.info(
                    "Name the metric to rank the runs by (--search-metric NAME, or "
                    "hyperparams_config.objective.metric) and the sweep says which won"
                )
            return
        ranked = []
        for index, combo, metrics in scored:
            key = next((k for k in _score_keys(metric) if k in metrics), None)
            if key is not None:
                ranked.append((float(metrics[key]), index, combo, key))
        if not ranked:
            logger.warning("No sweep run logged '{}' (or val_{}): nothing to rank", metric, metric)
            return
        pick = min if direction == "minimize" else max
        value, index, combo, key = pick(ranked, key=lambda item: item[0])
        logger.success(
            "Best sweep run {}: {}={:.6f} with {} ({} of {} runs ranked, {})",
            index,
            key,
            value,
            combo,
            len(ranked),
            len(scored),
            direction,
        )

    @staticmethod
    def _report_sweep_result(
        sweep_id: str,
        total: int,
        failures: int,
        pipeline: Optional[str] = None,
        env: Optional[str] = None,
    ) -> int:
        """Final sweep summary and exit code, shared by the sequential and
        parallel paths so both report identically."""
        logger.info(
            "Sweep {} finished: {}/{} run(s) succeeded. Compare them: {}",
            sweep_id,
            total - failures,
            total,
            _sweep_runs_command(sweep_id, pipeline, env),
        )
        if failures:
            logger.error("Sweep completed with {} failed run(s)", failures)
            # The code a failed `ducta start` run exits with.
            return ExitCode.EXECUTION_ERROR.value
        logger.success("Ducta sweep execution completed successfully")
        return ExitCode.SUCCESS.value

    def _parallel_worker_args(self, exec_obj) -> Dict[str, Any]:
        """Everything a worker process needs to rebuild this run's Context."""
        base_output_path = None
        try:
            gs = getattr(exec_obj.context, "global_config", {}) or {}
            base_output_path = gs.get("output_path") or getattr(
                exec_obj.context, "output_path", None
            )
        except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
            logger.debug("Could not resolve output_path for trial isolation: {}", e)
        # The project root, not --base-path as typed: a relative --base-path was
        # relative to where the user stood, and the workers start from the
        # project root this process has already moved to.
        project_root = self._config_manager.project_root if self._config_manager else None
        return {
            "env": self.config.env,
            "pipeline": self.config.pipeline,
            "base_output_path": str(base_output_path) if base_output_path else None,
            "base_path": str(project_root) if project_root else self.config.base_path,
            "node": self.config.node,
            "start_date": self.config.start_date,
            "end_date": self.config.end_date,
            "model_version": self.config.model_version,
        }

    def _run_trials_parallel(self, exec_obj, trials, search_id: str, workers: int):
        """Run pre-generated trials concurrently, one process each."""
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor, as_completed

        from ducta.core.sweep_worker import (
            build_payloads,
            run_trial_in_process,
            shared_prefix_path,
        )

        mp_context = multiprocessing.get_context("spawn")

        worker_args = self._parallel_worker_args(exec_obj)
        if not worker_args["base_output_path"]:
            logger.warning(
                "Cannot resolve output_path, so parallel trials cannot be given "
                "isolated output directories and would clobber each other's node "
                "outputs. Falling back to sequential execution."
            )
            return None

        if not trials:
            return []

        first_trial, *rest_trials = trials
        shared_path = shared_prefix_path(worker_args["base_output_path"], search_id)

        logger.info(
            "Running trial {} first (sequentially) into the shared prefix {} — "
            "the rest run in parallel afterward.",
            first_trial["index"],
            shared_path,
        )
        first_payload = build_payloads([first_trial], search_id=search_id, **worker_args)[0]
        first_payload["output_path"] = shared_path

        with ProcessPoolExecutor(max_workers=workers, mp_context=mp_context) as pool:
            # Trial 1 runs alone, but in a worker like the rest. A trial takes
            # over the process it runs in — it removes every log sink,
            # redirects stdout and changes directory — so running it here left
            # the CLI with no logging at all for the rest of the sweep.
            first_outcome = _trial_outcome(
                pool.submit(run_trial_in_process, first_payload), first_payload
            )
            outcomes = [first_outcome]

            read_fallback_paths: List[str] = []
            if first_outcome.get("failed"):
                logger.warning(
                    "Trial {} failed ({}); the rest will run without the read fallback "
                    "(each trial resolves its inputs entirely on its own).",
                    first_trial["index"],
                    first_outcome.get("reason"),
                )
            else:
                read_fallback_paths = [shared_path]

            if not rest_trials:
                return outcomes

            payloads = build_payloads(
                rest_trials,
                search_id=search_id,
                read_fallback_paths=read_fallback_paths,
                **worker_args,
            )
            logger.info(
                "Running {} more trial(s) across {} worker process(es); each writes to "
                "its own directory under {}/_trials/{}",
                len(payloads),
                workers,
                worker_args["base_output_path"],
                search_id,
            )
            futures = {pool.submit(run_trial_in_process, payload): payload for payload in payloads}
            for future in as_completed(futures):
                outcomes.append(_trial_outcome(future, futures[future]))
        return sorted(outcomes, key=lambda o: o.get("index") or 0)

    @staticmethod
    def _build_trial_hyperparams(
        base_hyperparams: Optional[Dict[str, Any]],
        params: Dict[str, Any],
        run_id: str,
        index: int,
    ) -> Dict[str, Any]:
        """Merge one sweep/search trial's params onto the shared base and stamp
        which run/index produced them."""
        hyperparams = {**(base_hyperparams or {}), **params}
        hyperparams["sweep_id"] = run_id
        hyperparams["sweep_index"] = index
        return hyperparams

    def _run_trial(self, exec_obj, hyperparams: Dict[str, Any], trial_index: int):
        """Execute one sweep/search trial."""
        from ducta.console.ux import view

        # Each trial is a run of its own: its own node lines and check counts.
        nodes = exec_obj.get_pipeline_info(self.config.pipeline).get("nodes", []) or []
        view.reset_run(nodes, self._output_names(exec_obj, nodes))
        if not self.config.sweep_reuse_upstream:
            return exec_obj.run_pipeline(
                pipeline_name=self.config.pipeline,
                node_name=self.config.node,
                start_date=self.config.start_date,
                end_date=self.config.end_date,
                model_version=self.config.model_version,
                hyperparams=hyperparams,
            )

        # Trial 1 has nothing to reuse yet and must build the prefix. From trial 2 on
        # only the training nodes (and what reads them) run again: the nodes before
        # them get the same input and no hyperparameter, so their outputs stand.
        node_names = (
            self._trial_nodes(exec_obj) if trial_index > 1 and not self.config.node else None
        )
        if node_names and trial_index == 2:
            logger.info(
                "Trials 2 and later run {} and reuse the outputs of the nodes before it "
                "(--no-sweep-reuse recomputes every node)",
                ", ".join(node_names),
            )
        return exec_obj.run_pipeline_chain(
            pipeline_name=self.config.pipeline,
            node_name=self.config.node,
            start_date=self.config.start_date,
            end_date=self.config.end_date,
            model_version=self.config.model_version,
            hyperparams=hyperparams,
            reuse_upstream=trial_index > 1,
            rerun_all=False,
            node_names=node_names,
            only=self.config.only,
        )

    def _trial_nodes(self, exec_obj) -> Optional[List[str]]:
        """The training nodes of the pipeline and everything downstream of them.

        None (run every node) when no node is ``ml_stage: training``: then there is
        no telling which nodes the hyperparameters reach.
        """
        try:
            from ducta.core.dependency_resolver import DependencyResolver

            nodes = list(exec_obj.get_pipeline_info(self.config.pipeline).get("nodes") or [])
            configs = getattr(exec_obj.context, "nodes_config", {}) or {}
            node_configs = {n: (configs.get(n) or {}) for n in nodes}
            selected = {
                n for n, cfg in node_configs.items() if str(cfg.get("ml_stage") or "") == "training"
            }
            if not selected or selected == set(nodes):
                return None
            # node -> the nodes that depend on it
            dependents = DependencyResolver.build_dependency_graph(nodes, node_configs)
            pending = list(selected)
            while pending:
                for child in dependents.get(pending.pop(), ()):
                    if child not in selected:
                        selected.add(child)
                        pending.append(child)
            if selected == set(nodes):
                return None
            return [n for n in nodes if n in selected]
        except Exception as e:  # noqa: BLE001 — falls back to running every node
            logger.debug("Could not narrow the trial to its training nodes: {}", e)
            return None

    def _make_trial_runner(self, exec_obj, base_hyperparams, run_id: str, n_trials: int):
        """Build a ``(params, index) -> RunResult`` callable for a search
        strategy's sequential fallback path — the same shape needed by
        ``_execute_search`` and by ``_run_search_parallel``'s replay when
        parallel execution isn't available."""

        def run_trial(params, index):
            hyperparams = self._build_trial_hyperparams(base_hyperparams, params, run_id, index)
            logger.info("Trial {}/{}: {}", index, n_trials, params)
            return self._run_trial(exec_obj, hyperparams, trial_index=index)

        return run_trial

    def _execute_search(self, exec_obj, base_hyperparams) -> int:
        """Drive a real search strategy from the pipeline's hyperparams_config."""
        from ducta.core.sweep import new_search_id, run_search
        from ducta.mlrun.hyperparams import HyperparamConfigError
        from ducta.mlrun.search import SearchError, build_search_strategy, resolve_objective

        hp_config = self._resolve_hyperparams_config(exec_obj)
        if hp_config is None:
            logger.error(
                "--search needs a hyperparams_config for pipeline '{}'. Declare one "
                "(hyperparams_config in the pipeline config, or hyperparams_config_path "
                "in global_config) with an algorithm, a search_space and an "
                "objective.metric. Use --sweep FILE for a plain grid instead.",
                self.config.pipeline,
            )
            return ExitCode.VALIDATION_ERROR.value

        try:
            metric, direction = resolve_objective(hp_config)
            if self.config.search_metric:
                metric = self.config.search_metric
            strategy = build_search_strategy(
                hp_config,
                n_trials=self.config.search_trials,
                seed=self._resolve_seed(exec_obj),
                study_name=hp_config.study_name,
            )
        except (SearchError, HyperparamConfigError) as e:
            logger.error("Invalid search configuration: {}", e)
            return ExitCode.VALIDATION_ERROR.value

        self._warn_if_sweep_without_validation_split(exec_obj)
        if metric.startswith("test_"):
            logger.warning(
                "Search objective is '{}': selecting hyperparameters on a test metric "
                "invalidates it as an unbiased estimate. Point objective.metric at a "
                "validation metric (e.g. val_{}).",
                metric,
                metric[len("test_") :],
            )

        search_id = new_search_id()
        logger.info(
            "Starting {} search {} on pipeline '{}': up to {} trial(s), optimizing {} ({})",
            hp_config.algorithm,
            search_id,
            self.config.pipeline,
            strategy.n_trials,
            metric,
            direction,
        )

        parallel = self.config.sweep_parallel
        if parallel > 1 and hp_config.algorithm == "bayesian":
            logger.warning(
                "Bayesian search chooses each trial from the results of the previous "
                "ones, so it cannot be run in parallel without discarding exactly the "
                "feedback that makes it Bayesian. Running sequentially; use "
                "algorithm='random' with --sweep-parallel to trade sample efficiency "
                "for wall-clock."
            )
            parallel = 1

        if parallel > 1:
            self._warn_if_parallel_spark(exec_obj, parallel)
            outcome = self._run_search_parallel(
                exec_obj, strategy, metric, base_hyperparams, search_id, parallel
            )
        else:
            run_trial = self._make_trial_runner(
                exec_obj, base_hyperparams, search_id, strategy.n_trials
            )
            outcome = run_search(strategy, metric, run_trial, search_id=search_id)

        for trial in outcome.trials:
            if trial.failed:
                logger.error("Trial {} failed: {}", trial.index, trial.reason)

        logger.info(
            "Search {} finished: {}/{} trial(s) scored. Compare them: {}",
            search_id,
            outcome.succeeded,
            len(outcome.trials),
            _sweep_runs_command(search_id, self.config.pipeline, getattr(self.config, "env", None)),
        )
        if outcome.best_params is not None:
            logger.success(
                "Best {}={:.6f} with {}", metric, outcome.best_score, outcome.best_params
            )
            self._announce_search_winner(search_id, metric, direction)
            if self.config.quiet:
                # `-q` hid every line of a search, the best trial included; `start -q`
                # keeps one line, and so does a search.
                print(
                    f"✓ search {search_id} · best {metric}={outcome.best_score:.6f} · "
                    f"{outcome.succeeded}/{len(outcome.trials)} trial(s) scored",
                    file=sys.stderr,
                )
        else:
            logger.error(
                "No trial produced a usable '{}' value — nothing to select. Check that the "
                "training node logs that metric to the experiment tracker.",
                metric,
            )
            return ExitCode.EXECUTION_ERROR.value

        if outcome.failures:
            logger.error("Search completed with {} failed trial(s)", outcome.failures)
            return ExitCode.EXECUTION_ERROR.value
        logger.success("Ducta search execution completed successfully")
        return ExitCode.SUCCESS.value

    def _announce_search_winner(self, search_id: str, metric: str, direction: str) -> None:
        """Which registered version won the search, and the command that promotes it.

        Not when it does not beat the version in Production: the hint used to point
        at a promotion the gate then refused (exit 4).
        """
        from ducta.console.mlops_commands import production_score, search_winner

        env = getattr(self.config, "env", None)
        winner = search_winner(search_id, metric, direction, env, self.config.pipeline)
        if winner is None:
            return
        name, version, score = winner
        current = production_score(name, metric, env, self.config.pipeline)
        if current is not None and current[0] != version:
            prod_version, prod_score = current
            better = score > prod_score if direction == "maximize" else score < prod_score
            if not better:
                logger.info(
                    "Best trial: {} v{} ({}={:.4f}) does not beat Production v{} ({:.4f}): "
                    "nothing to promote",
                    name,
                    version,
                    metric,
                    score,
                    prod_version,
                    prod_score,
                )
                return
        logger.success(
            "Best model: {} v{} ({}={:.4f}) · promote it with: ducta model promote {} {} "
            "production{}",
            name,
            version,
            metric,
            score,
            name,
            version,
            f" -e {env}" if env else "",
        )

    def _run_search_parallel(
        self, exec_obj, strategy, metric: str, base_hyperparams, search_id: str, workers: int
    ):
        """Run a grid/random search with concurrent trials."""
        from ducta.core.sweep import SearchOutcome, TrialOutcome, run_search

        proposals = []
        while (params := strategy.ask()) is not None:
            proposals.append(params)

        trials = []
        for index, params in enumerate(proposals, start=1):
            hyperparams = self._build_trial_hyperparams(base_hyperparams, params, search_id, index)
            trials.append({"index": index, "params": params, "hyperparams": hyperparams})

        results = self._run_trials_parallel(exec_obj, trials, search_id, workers)
        if results is None:
            queued = iter(proposals)

            class _Replay:
                direction = strategy.direction
                n_trials = strategy.n_trials

                def ask(self_inner):
                    return next(queued, None)

                def tell(self_inner, params, score):
                    strategy.tell(params, score)

                @property
                def best(self_inner):
                    return strategy.best

            run_trial = self._make_trial_runner(
                exec_obj, base_hyperparams, search_id, strategy.n_trials
            )
            return run_search(_Replay(), metric, run_trial, search_id=search_id)

        outcome = SearchOutcome(search_id=search_id, metric=metric, direction=strategy.direction)
        for result in results:
            params = result["params"]
            metrics = result["metrics"] or {}
            score = None
            failed = bool(result["failed"])
            reason = result["reason"]

            if not failed:
                if metric in metrics:
                    score = float(metrics[metric])
                else:
                    failed = True
                    reason = (
                        f"run logged no '{metric}' metric "
                        f"(logged: {', '.join(sorted(metrics)) or 'none'})"
                    )

            strategy.tell(params, score)
            outcome.trials.append(
                TrialOutcome(
                    index=result["index"],
                    params=params,
                    score=score,
                    failed=failed,
                    reason=reason,
                )
            )

        best = strategy.best
        if best is not None:
            outcome.best_params, outcome.best_score = best
        return outcome

    def _resolve_hyperparams_config(self, exec_obj):
        """Fetch the pipeline's HyperparamConfig via the Context, if any."""
        try:
            context = exec_obj.context
            if hasattr(context, "get_pipeline_ml_info"):
                ml_info = context.get_pipeline_ml_info(self.config.pipeline) or {}
                return ml_info.get("hyperparams_config")
        except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
            logger.debug("Could not resolve hyperparams_config: {}", e)
        return None

    def _resolve_seed(self, exec_obj):
        """Global random seed, so a random/Bayesian search is reproducible."""
        try:
            gs = getattr(exec_obj.context, "global_config", {}) or {}
            seed = gs.get("random_seed")
            return int(seed) if seed is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _warn_if_parallel_spark(exec_obj, parallel: int) -> None:
        """Warn when Spark-backed pipelines run sweep/search trials in parallel."""
        spark = getattr(exec_obj.context, "spark", None)
        if spark is not None:
            logger.warning(
                "Pipeline uses Spark and sweep_parallel={} was requested: each worker "
                "process opens its own SparkSession/JVM, multiplying driver memory and "
                "startup cost. Consider --sweep-parallel=1 for Spark-backed pipelines, "
                "or reduce it.",
                parallel,
            )

    def _warn_if_sweep_without_validation_split(self, exec_obj) -> None:
        try:
            pipelines_config = getattr(exec_obj.context, "pipelines_config", {}) or {}
            pipeline_cfg = pipelines_config.get(self.config.pipeline, {}) or {}
            split = pipeline_cfg.get("split")
            if split is not None and hasattr(split, "model_dump"):
                split = split.model_dump()
            val_size = split.get("val_size") if isinstance(split, dict) else None
        except Exception:  # noqa: BLE001 — falls back: the CLI reports it instead of a traceback
            return
        if not split:
            logger.warning(
                "Sweep on pipeline '{}' without a declarative split: nothing enforces that candidates are selected on validation data. Define 'split' with 'val_size' in the pipeline config.",
                self.config.pipeline,
            )
        elif not val_size:
            logger.warning(
                "Sweep on pipeline '{}' whose split has no 'val_size': selecting the best run by test metrics invalidates the test estimate. Add 'val_size' to the split and select on validation metrics.",
                self.config.pipeline,
            )
