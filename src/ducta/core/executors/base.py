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

from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger  # type: ignore

from ducta.check import (
    QualityCheckError,
    QualityChecksFailed,
    QualityGateBlocked,
    QualityOutputManager,
    QualityReport,
    QualityReporter,
    SanityPhaseRunner,
)
from ducta.core.errors import MLOpsRequiredError, PipelineNotFoundError, SanityCheckFailedError
from ducta.core.execution.quality import render_blocked_report, seed_preflight_verdicts
from ducta.core.execution.runner import NodeExecutor
from ducta.core.mlops_auto_config import MLOpsAutoConfigurator
from ducta.core.mlops_integration import MLOpsExecutorIntegration
from ducta.core.pipeline_state import UnifiedPipelineState
from ducta.core.settings import (
    DEFAULT_EXECUTION_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    CoreSettings,
)
from ducta.core.split_validator import document_split_semantics
from ducta.core.utils import extract_pipeline_nodes
from ducta.gate.input import InputLoader
from ducta.gate.output import DataOutputManager
from ducta.setting.contexts import Context
from ducta.stream.constants import PipelineType

try:
    from ducta.core.mlflow_node_executor import MLflowNodeExecutor
    from ducta.mlrun.mlflow import MLflowPipelineTracker

    MLFLOW_INTEGRATION_AVAILABLE = True
except ImportError:  # the mlops extra is not installed: used only behind this flag
    MLFLOW_INTEGRATION_AVAILABLE = False


class _MLOpsRequiredError(Exception):
    """Internal sentinel: MLOps unavailability that must abort the pipeline
    because ``mlops_required`` is set. Caught and re-raised as a RuntimeError
    with a clear message by the caller — never meant to escape this module."""


class BaseExecutor:
    """Base class for pipeline executors."""

    DEFAULT_TIMEOUT_SECONDS = DEFAULT_EXECUTION_TIMEOUT_SECONDS
    MAX_TIMEOUT_SECONDS = MAX_TIMEOUT_SECONDS

    def __init__(self, context: Context, settings: Optional[CoreSettings] = None):
        self.context = context
        self.settings = settings or CoreSettings.from_context(context)

        self._mlops_pipeline_name: Optional[str] = None
        self.input_loader = InputLoader(self.context)
        self.output_manager = DataOutputManager(self.context)
        self.quality_output_manager = QualityOutputManager(self.context)
        self.is_ml_layer = getattr(self.context, "is_ml_layer", False)
        self.max_workers = self.settings.max_parallel_nodes
        self.timeout_seconds = self.settings.execution_timeout_seconds
        self._mlflow_enabled = self._should_enable_mlflow()
        self._mlflow_required = self.settings.mlops_required
        self._mlflow_tracker: Optional["MLflowPipelineTracker"] = None
        self.node_executor = self._build_node_executor()
        self.unified_state: Optional[UnifiedPipelineState] = None
        self.pipeline_status: str = "initializing"
        self._sanity_reports: Dict[str, QualityReport] = {}
        self._skipped_atomic_node: Optional[Dict[str, str]] = None
        self.last_run_metrics: Dict[str, float] = {}
        self.last_mlops_run_id: Optional[str] = None

    def _build_node_executor(self):
        """Build the node executor, with MLflow tracking when it is available.

        The plain ``NodeExecutor`` construction used to appear twice — once as
        the MLflow fallback and once as the default — so its seven arguments had
        to be kept in step by hand across two branches.
        """

        def _plain() -> NodeExecutor:
            return NodeExecutor(
                self.context,
                self.input_loader,
                self.output_manager,
                self.max_workers,
                mlops_context=None,
                quality_output_manager=self.quality_output_manager,
                settings=self.settings,
            )

        if not (self._mlflow_enabled and MLFLOW_INTEGRATION_AVAILABLE):
            return _plain()

        try:
            self._mlflow_tracker = MLflowPipelineTracker.from_context(self.context)
            executor = MLflowNodeExecutor(
                self.context,
                self.input_loader,
                self.output_manager,
                self._mlflow_tracker,
                self.max_workers,
                mlops_context=None,
                quality_output_manager=self.quality_output_manager,
                settings=self.settings,
            )
            logger.info("MLflow integration enabled for pipeline execution")
            return executor
        except Exception as e:
            if self._mlflow_required:
                raise MLOpsRequiredError(f"MLflow initialization failed: {e}") from e
            logger.warning("Could not enable MLflow: {}. Falling back to standard executor.", e)
            self._mlflow_tracker = None
            return _plain()

    def _should_enable_mlflow(self) -> bool:
        """Whether MLflow tracking should be wired in for this run."""
        if not MLFLOW_INTEGRATION_AVAILABLE:
            return False
        return self.settings.mlflow_enabled

    def _should_init_mlops(self, pipeline: Dict[str, Any]) -> bool:
        """Whether *this pipeline* warrants experiment tracking.

        Scoped to the pipeline's own nodes. It used to be handed
        ``self.context.nodes_config`` — every node in the project — which made
        the answer "yes" for a plain ETL as soon as any ML node existed anywhere
        in the same configuration. In practice it did not matter, because
        nothing on the execution path called this at all: the only caller was a
        lazily-initialising ``mlops_context`` property that no production code
        read, so ``_start_mlops_integration`` opened a tracking run for every
        pipeline regardless. That is why a scaffolded batch ETL created an
        ``experiment_tracking/`` tree and logged "Ended MLOps run".
        """
        gs = getattr(self.context, "global_config", {}) or {}
        nodes_config = getattr(self.context, "nodes_config", {}) or {}
        pipeline_nodes = {
            name: (nodes_config.get(name) or {}) for name in extract_pipeline_nodes(pipeline)
        }
        # Called on the class: every MLOpsAutoConfigurator method is a
        # classmethod, so holding an instance bought nothing but one more piece
        # of per-executor state to keep alive.
        return MLOpsAutoConfigurator.should_init_mlops_for_pipeline(pipeline_nodes, gs)

    def _prepare_ml_info(
        self,
        pipeline_name: str,
        model_version: Optional[str],
        hyperparams: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Prepare ML-specific information."""
        ml_info: Dict[str, Any] = {}
        pipeline_ml_config: Dict[str, Any] = {}
        merged_hyperparams = dict(hyperparams or {})
        final_model_version = model_version or getattr(self.context, "default_model_version", None)
        pipeline_name_lower = pipeline_name.lower()
        is_experiment = "experiment" in pipeline_name_lower or "tuning" in pipeline_name_lower

        if hasattr(self.context, "get_pipeline_ml_config"):
            pipeline_ml_config = self.context.get_pipeline_ml_config(pipeline_name) or {}
            final_model_version = (
                model_version
                or pipeline_ml_config.get("model_version")
                or getattr(self.context, "default_model_version", None)
            )
            merged_hyperparams.update(getattr(self.context, "default_hyperparams", {}) or {})
            merged_hyperparams.update(pipeline_ml_config.get("hyperparams", {}) or {})
            if hyperparams:
                merged_hyperparams.update(hyperparams)

            ml_info.update(
                {
                    "model_version": final_model_version,
                    "hyperparams": merged_hyperparams,
                    "pipeline_config": pipeline_ml_config,
                    "project_name": getattr(self.context, "project_name", ""),
                    "is_experiment": is_experiment,
                }
            )

        elif self.is_ml_layer:
            merged_hyperparams.update(getattr(self.context, "default_hyperparams", {}) or {})
            if hyperparams:
                merged_hyperparams.update(hyperparams)
            ml_info = {
                "model_version": final_model_version,
                "hyperparams": merged_hyperparams,
                "pipeline_config": pipeline_ml_config,
                "is_experiment": is_experiment,
            }

        if ml_info:
            ml_info.setdefault("seed", self._resolve_global_seed())
            ml_info.setdefault("split", self._get_pipeline_split_config(pipeline_name))

        return ml_info

    def _get_pipeline_split_config(self, pipeline_name: str) -> Optional[Dict[str, Any]]:
        """Fetch the declarative split block from the pipeline config, if any."""
        pipelines_config = getattr(self.context, "pipelines_config", {}) or {}
        pipeline_cfg = pipelines_config.get(pipeline_name, {}) or {}
        split = pipeline_cfg.get("split")
        if split is not None and hasattr(split, "model_dump"):
            split = split.model_dump()

        if split:
            semantics_doc = document_split_semantics(split)
            logger.debug("Pipeline '{}' train/test split config:\n{}", pipeline_name, semantics_doc)

        return split

    def _resolve_global_seed(self) -> Optional[int]:
        """Resolve global random seed from settings (dict or object form)."""
        return self.settings.random_seed

    def _apply_global_seed(self) -> None:
        """Seed the process-wide RNGs for reproducibility. Best-effort."""
        seed = self._resolve_global_seed()
        if seed is None:
            return

        try:
            import random

            random.seed(seed)

            try:
                import numpy as np  # type: ignore

                np.random.seed(seed)
            except ImportError:
                pass

            try:
                import torch  # type: ignore

                torch.manual_seed(seed)
            except ImportError:
                pass
            logger.info(f"Applied global random seed: {seed}")
            if self.is_ml_layer and getattr(self, "max_workers", 1) > 1:
                logger.warning(
                    "Global seed is set once at pipeline start, but nodes run on "
                    "parallel threads sharing the process-wide RNG, so global "
                    "random/numpy calls inside nodes are not reproducible under "
                    "parallelism. For deterministic per-node randomness build a "
                    "local generator from ml_context['node_seed'] "
                    "(e.g. numpy.random.default_rng(ml_context['node_seed']))."
                )
        except Exception as e:  # noqa: BLE001 — logged: the executor records the failure and goes on
            logger.warning(f"Failed to apply random seed: {e}")

    def _log_pipeline_start(
        self, pipeline_name: str, ml_info: Dict[str, Any], pipeline_type: str
    ) -> None:
        """Log pipeline execution start."""
        if self.is_ml_layer:
            logger.info("Starting {} ML Pipeline: '{}'", pipeline_type, pipeline_name)
            logger.info("Project: {}", ml_info.get("project_name", "Unknown"))

            if self._resolve_global_seed() is None:
                logger.warning(
                    "ML pipeline '{}' is running WITHOUT random_seed: results will "
                    "not be reproducible. Set global_config.random_seed.",
                    pipeline_name,
                )

            model_version = ml_info.get("model_version")
            if model_version and str(model_version).lower() != "none":
                # The pipeline's own label, not a registry version (those are v1, v2…).
                logger.info("Pipeline model_version: {}", model_version)
        else:
            # An ML pipeline runs on the batch executor: say the type the project gave it.
            pipelines = getattr(self.context, "pipelines_config", {}) or {}
            declared = (pipelines.get(pipeline_name) or {}).get("type") or pipeline_type
            label = str(getattr(declared, "value", declared)).lower()
            logger.info("Running {} pipeline '{}'", label, pipeline_name)
        hyperparams = (ml_info or {}).get("hyperparams")
        if hyperparams:
            # Once per run, not once per node: every ML node got the same merge.
            logger.info("Hyperparameters: {}", json.dumps(hyperparams, default=str))

    def _get_node_configs(self, pipeline_nodes: List[str]) -> Dict[str, Dict[str, Any]]:
        """Collect node configs for the nodes present in a pipeline."""
        nodes_config = getattr(self.context, "nodes_config", {}) or {}
        return {
            node_name: (nodes_config[node_name] or {})
            for node_name in pipeline_nodes
            if node_name in nodes_config
        }

    def get_pipeline_config(self, pipeline_name: str) -> Dict[str, Any]:
        """Get pipeline configuration from context."""
        pipeline = self.context.pipelines.get(pipeline_name)
        if not pipeline:
            raise PipelineNotFoundError(pipeline_name, list(self.context.pipelines))
        return pipeline

    def _aggregate_and_persist_quality_summary(self) -> None:
        """Aggregate and persist global quality summary after pipeline execution."""
        try:
            if not hasattr(self.context, "quality_output_paths"):
                logger.debug("No quality outputs to aggregate")
                return

            quality_outputs = self.context.quality_output_paths
            if not quality_outputs:
                logger.debug("Pipeline quality output list is empty, skipping aggregation")
                return

            outputs_by_type = defaultdict(list)
            outputs_by_node = defaultdict(list)

            for output_path in quality_outputs:
                report_type = output_path.report_type
                node_name = output_path.node_name

                outputs_by_type[report_type].append(output_path)
                outputs_by_node[node_name].append(output_path)

            logger.debug(
                f"Aggregating quality outputs: {len(quality_outputs)} total outputs "
                f"({len(outputs_by_type)} types, {len(outputs_by_node)} nodes)"
            )

            for report_type, outputs in outputs_by_type.items():
                logger.debug(f"  {report_type}: {len(outputs)} reports")

            if self._global_summary_enabled():
                self._persist_global_quality_summary(outputs_by_type, outputs_by_node)

        except Exception as e:  # noqa: BLE001 — logged: the executor records the failure and goes on
            logger.error(f"Failed to aggregate quality summary: {e}")

    def _global_summary_enabled(self) -> bool:
        """Whether the project asks for a run summary: ``quality.output.global_summary: true``."""
        output = (self.settings.quality or {}).get("output")
        return isinstance(output, dict) and bool(output.get("global_summary", False))

    def _default_summary_path(self) -> str:
        """``<quality reports>/global_summary/<pipeline>/<run id>``, next to the reports.

        It was ``./.quality/global_summary``: relative to wherever the command ran,
        outside the environment's output, and overwritten by every run.
        """
        from ducta.core.ledger import ledger_for

        output = (self.settings.quality or {}).get("output")
        base_path = output.get("base_path") if isinstance(output, dict) else None
        run_id = ledger_for(self.context).run_id or f"run_{int(time.time())}"
        return self.quality_output_manager.summary_path(
            base_path, self._mlops_pipeline_name or "_adhoc", run_id
        )

    def _persist_global_quality_summary(
        self,
        outputs_by_type: Dict[str, List],
        outputs_by_node: Dict[str, List],
    ) -> None:
        """Write the run's quality summary as JSON, next to its reports."""
        try:
            output_path = self._default_summary_path()
            logger.info(f"Persisting global quality summary to {output_path}.json")

            summary = {
                "timestamp": time.time(),
                "total_outputs": sum(len(v) for v in outputs_by_type.values()),
                "outputs_by_type": {
                    k: [{"node": o.node_name, "path": o.output_path} for o in v]
                    for k, v in outputs_by_type.items()
                },
                "outputs_by_node": {
                    k: [{"type": o.report_type, "path": o.output_path} for o in v]
                    for k, v in outputs_by_node.items()
                },
            }

            Path(output_path).parent.mkdir(parents=True, exist_ok=True)

            with open(f"{output_path}.json", "w") as f:
                json.dump(summary, f, indent=2, default=str)

            logger.info("Global quality summary persisted successfully")

        except Exception as e:  # noqa: BLE001 — logged: the executor records the failure and goes on
            logger.warning(f"Failed to persist global quality summary: {e}")

    def _run_preflight_sanity_checks(
        self,
        node_configs: Dict[str, Dict[str, Any]],
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, QualityReport]:
        has_sanity_checks = any(
            (nc.get("sanity_checks") or {}).get("enabled", True)
            for nc in node_configs.values()
            if nc.get("sanity_checks")
        )

        if not has_sanity_checks:
            logger.debug("No preflight sanity checks configured for this pipeline")
            return {}

        logger.info("Running preflight sanity checks...")

        try:
            from ducta.check.profiles import load_profiles as _load_profiles

            _gs = getattr(self.context, "global_config", {}) or {}
            _profiles = _load_profiles(_gs) if isinstance(_gs, dict) else {}
        except Exception:  # noqa: BLE001 — falls back: the executor records the failure and goes on
            _profiles = {}

        runner = SanityPhaseRunner(fail_fast=True, profiles=_profiles)
        pipeline_config = {"nodes": node_configs}
        try:
            reports = runner.run_preflight_checks(
                pipeline_config,
                self.context,
                pipeline_name=self._mlops_pipeline_name or "_adhoc",
                start_date=start_date,
                end_date=end_date,
            )
        except QualityGateBlocked as e:
            render_blocked_report(e)
            raise
        except QualityCheckError as e:
            # A failed check is a verdict on the data (exit 4, as the same check
            # failing inside the node), not an unexpected error.
            raise SanityCheckFailedError(e.node_name or "?", 1, detail=str(e)) from e
        except QualityChecksFailed as e:
            render_blocked_report(e)
            raise SanityCheckFailedError(
                e.dataset_name,
                e.errors_count,
                detail="; ".join(str(r.message) for r in e.results if getattr(r, "is_error", False))
                or None,
            ) from e

        QualityReporter().render_pipeline_summary(reports, show_details=True)
        seed_preflight_verdicts(self.context, reports)

        logger.info(
            "Preflight sanity checks completed: {} node(s) checked, {} error(s)",
            len(reports),
            sum(r.errors_count for r in reports.values()),
        )

        return reports

    def _end_mlops_run(
        self,
        success: bool,
        mlops_integration: Optional[MLOpsExecutorIntegration],
        mlops_run_id: Optional[str],
    ) -> None:
        """Close MLOps run with given status."""
        if not mlops_integration or not mlops_run_id:
            return

        try:
            if success:
                self.last_run_metrics = mlops_integration.end_pipeline_run(mlops_run_id) or {}
            else:
                from ducta.mlrun.experiment_tracking import RunStatus

                self.last_run_metrics = (
                    mlops_integration.end_pipeline_run(mlops_run_id, status=RunStatus.FAILED) or {}
                )
            self.last_mlops_run_id = mlops_run_id
        except Exception as e:  # noqa: BLE001 — logged: the executor records the failure and goes on
            log_fn = logger.warning if success else logger.error
            msg = (
                f"Failed to end MLOps run {mlops_run_id}"
                + (
                    " — pipeline completed but tracking record may be incomplete"
                    if success
                    else " — failed to record failure"
                )
                + f": {e}"
            )
            log_fn(msg)

    def _build_ml_info(
        self,
        pipeline_name: str,
        model_version: Optional[str],
        hyperparams: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Build or fetch the ml_info and apply CLI overrides."""
        if hasattr(self.context, "get_pipeline_ml_info"):
            ml_info = self.context.get_pipeline_ml_info(pipeline_name) or {}
        else:
            ml_info = self._prepare_ml_info(pipeline_name, model_version, hyperparams)

        if model_version is not None:
            ml_info["model_version"] = model_version
            ml_info["cli_model_version"] = model_version

        if hyperparams:
            merged_h = dict(ml_info.get("hyperparams", {}) or {})
            merged_h.update(hyperparams)
            ml_info["hyperparams"] = merged_h
            # Kept apart so a node's own hyperparams (merged later) cannot override
            # what this run was explicitly asked to use.
            ml_info["cli_hyperparams"] = {
                k: v for k, v in hyperparams.items() if k not in ("sweep_id", "sweep_index")
            }

        final_h = ml_info.get("hyperparams")
        if isinstance(final_h, dict):
            for reserved in ("sweep_id", "sweep_index"):
                if reserved in final_h:
                    ml_info[reserved] = final_h.pop(reserved)

        ml_info.setdefault("seed", self._resolve_global_seed())
        ml_info.setdefault("split", self._get_pipeline_split_config(pipeline_name))
        ml_info.setdefault("cv_folds", self._resolve_cv_folds(pipeline_name, ml_info))

        return ml_info

    def _resolve_cv_folds(self, pipeline_name: str, ml_info: Dict[str, Any]) -> Optional[int]:
        """Resolve the cross-validation fold count for this pipeline."""
        try:
            pipelines_config = getattr(self.context, "pipelines_config", {}) or {}
            pipeline_cfg = pipelines_config.get(pipeline_name, {}) or {}
            if hasattr(pipeline_cfg, "model_dump"):
                pipeline_cfg = pipeline_cfg.model_dump()
            if isinstance(pipeline_cfg, dict) and pipeline_cfg.get("cv_folds") is not None:
                return int(pipeline_cfg["cv_folds"])
        except (TypeError, ValueError) as e:
            logger.debug("Could not read cv_folds from pipeline config: {}", e)

        hp_cfg = ml_info.get("hyperparams_config")
        folds = getattr(hp_cfg, "cv_folds", None)
        if folds is not None:
            try:
                return int(folds)
            except (TypeError, ValueError):
                logger.debug("Ignoring non-integer cv_folds on hyperparams_config: {!r}", folds)
        return None

    def _start_mlops_integration(
        self,
        pipeline: Dict[str, Any],
        pipeline_name: str,
        ml_info: Dict[str, Any],
    ) -> Tuple[Optional[MLOpsExecutorIntegration], Optional[str]]:
        """Initialize MLOps integration and start a pipeline run if available."""
        mlops_integration: Optional[MLOpsExecutorIntegration] = None
        mlops_run_id: Optional[str] = None
        experiment_id: Optional[str] = None

        if not self.settings.mlops_enabled:
            logger.debug("MLOps tracking disabled via global config (mlops_enabled: false)")
            return None, None

        if not self._should_init_mlops(pipeline):
            logger.debug(
                "MLOps tracking skipped for '{}': no ML nodes in this pipeline. "
                "Set mlops_enabled: true to track it anyway.",
                pipeline_name,
            )
            return None, None

        try:
            mlops_integration = MLOpsExecutorIntegration(
                context=self.context,
                auto_init=True,
                pipeline_name=pipeline_name,
            )
            if not mlops_integration.is_available():
                if self._mlflow_required:
                    raise _MLOpsRequiredError(
                        "MLOps initialization failed and is required by config "
                        "(mlops_required=true): storage backend / experiment tracker "
                        "could not be initialized (commonly a missing/unresolvable "
                        "'output_path')."
                    )
                return mlops_integration, None

            pipeline_type = pipeline.get("type", PipelineType.BATCH.value)
            description = ml_info.get("description") or ""

            tags = {
                "project_name": str(ml_info.get("project_name") or ""),
                "model_name": str(ml_info.get("model_name") or pipeline_name),
                "pipeline_type": str(pipeline_type),
            }

            experiment_id = mlops_integration.create_pipeline_experiment(
                pipeline_name=pipeline_name,
                pipeline_type=str(pipeline_type),
                description=description,
                tags=tags,
            )

            if experiment_id:
                run_params = dict(ml_info.get("hyperparams") or {})
                if ml_info.get("seed") is not None:
                    run_params["seed"] = ml_info["seed"]
                split_cfg = ml_info.get("split")
                if isinstance(split_cfg, dict):
                    run_params.update(
                        {f"split_{k}": v for k, v in split_cfg.items() if v is not None}
                    )

                run_tags = {
                    "env": str(self.settings.env or ""),
                    "execution_mode": str(getattr(self.context, "execution_mode", "")),
                }
                if self.settings.project_id:
                    run_tags["project_id"] = str(self.settings.project_id)
                hp_cfg = ml_info.get("hyperparams_config")
                # The search's settings belong to a search's trials: a plain run that
                # merely has a hyperparams file did not search, and said it did.
                if hp_cfg is not None and ml_info.get("sweep_id"):
                    run_params["hp_algorithm"] = hp_cfg.algorithm
                    run_params["hp_cv_folds"] = hp_cfg.cv_folds
                    if hp_cfg.algorithm in ("random", "bayesian"):
                        run_params["hp_n_trials"] = hp_cfg.n_trials

                if ml_info.get("sweep_id"):
                    run_params["sweep_id"] = ml_info["sweep_id"]
                    if ml_info.get("sweep_index") is not None:
                        run_params["sweep_index"] = ml_info["sweep_index"]
                    run_tags["sweep_id"] = str(ml_info["sweep_id"])

                mlops_run_id = mlops_integration.start_pipeline_run(
                    experiment_id=experiment_id,
                    pipeline_name=pipeline_name,
                    model_version=str(ml_info.get("model_version") or ""),
                    hyperparams=run_params,
                    tags=run_tags,
                )

        except _MLOpsRequiredError as e:
            raise MLOpsRequiredError(f"experiment tracking unavailable: {e}") from e
        except Exception as e:
            if self._mlflow_required:
                raise MLOpsRequiredError(f"integration initialization failed: {e}") from e
            logger.warning(
                f"MLOps integration initialization failed: {e}. "
                f"Pipeline will execute without experiment tracking."
            )
            mlops_integration = None
            mlops_run_id = None

        return mlops_integration, mlops_run_id
