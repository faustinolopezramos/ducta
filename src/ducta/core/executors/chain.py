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

Pipeline chains: run them in order, skip a step whose outputs are up to date, and
record what each step produced. A mixin of
:class:`~ducta.core.executors.facade.PipelineExecutor`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, TypeVar

from loguru import logger  # type: ignore

from ducta.core.errors import (
    ChainExecutionError,
    ChainStepNotRefreshedError,
)
from ducta.core.executors._executor_state import _ExecutorState
from ducta.core.pipeline_validator import PipelineValidator
from ducta.core.results import PipelineRunResult, RunStatus
from ducta.core.settings import CHAIN_ON_GATE_BLOCKED_CONTINUE
from ducta.core.utils import extract_pipeline_nodes
from ducta.fsio import atomic_write_text
from ducta.gate.constants import WriteMode
from ducta.stream.constants import PipelineType

T = TypeVar("T")


#: The code fingerprint of a pipeline whose nodes are all declarative.
NO_NODE_CODE = "none"


class _ChainMixin(_ExecutorState):
    """Pipeline chains: run them in order, skip up-to-date steps, and record what each produced."""

    def plan_pipeline_chain(
        self,
        pipeline_name: str,
        node_name: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        reuse_upstream: bool = False,
        rerun_all: bool = False,
        node_names: Optional[List[str]] = None,
        only: bool = False,
    ) -> List[Tuple[str, str]]:
        """What :meth:`run_pipeline_chain` would do: ``[(pipeline, "run" | "reuse")]``.

        A node (``node_name``/``node_names``) or ``only`` runs the target alone: the
        pipelines it depends on are not run, their outputs are read as they are.
        Otherwise the chain runs in order, and an ancestor already up to date is
        reused when reuse is on."""
        chain = self._resolve_chain(pipeline_name, bool(only or node_name or node_names))
        self._force_reuse = bool(reuse_upstream)
        self._force_rerun_all = bool(rerun_all)
        return [
            (name, self._chain_step_action(name, pipeline_name, start_date, end_date))
            for name in chain
        ]

    def _resolve_chain(self, pipeline_name: str, alone: bool) -> List[str]:
        """The pipelines to go through, in order: the target last."""
        from ducta.setting.dependency_inference import merge_pipeline_depends_on
        from ducta.setting.pipeline_dependency_resolver import PipelineDependencyResolver

        if alone:
            return [pipeline_name]
        pipelines_config = getattr(self.context, "pipelines_config", {}) or {}
        nodes_config = getattr(self.context, "nodes_config", {}) or {}
        depends_on_map = merge_pipeline_depends_on(pipelines_config, nodes_config)
        if not depends_on_map.get(pipeline_name):
            return [pipeline_name]
        return PipelineDependencyResolver.resolve_execution_chain(
            pipeline_name, pipelines_config, depends_on_map
        )

    def _chain_step_action(
        self, name: str, target: str, start_date: Optional[str], end_date: Optional[str]
    ) -> str:
        """``"reuse"`` for an ancestor whose outputs are up to date and reuse is on."""
        if name == target:
            return "run"
        pipelines_config = getattr(self.context, "pipelines_config", {}) or {}
        if self._reuse_enabled_for(pipelines_config.get(name, {})) and self._pipeline_is_up_to_date(
            name, start_date, end_date
        ):
            return "reuse"
        return "run"

    def run_pipeline_chain(
        self,
        pipeline_name: str,
        node_name: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        model_version: Optional[str] = None,
        hyperparams: Optional[Dict[str, Any]] = None,
        execution_mode: Optional[str] = "async",
        reuse_upstream: bool = False,
        rerun_all: bool = False,
        node_names: Optional[List[str]] = None,
        only: bool = False,
    ) -> PipelineRunResult:
        """Execute *pipeline_name* and its transitive dependencies in topological order.

        A single node (``node_name``), a subset of the target's nodes
        (``node_names``) or ``only`` runs the target alone: the pipelines it
        depends on are not run, their outputs are read as they are."""
        self.reused_pipelines = []
        self._force_reuse = bool(reuse_upstream)
        self._force_rerun_all = bool(rerun_all)
        chain = self._resolve_chain(pipeline_name, bool(only or node_name or node_names))
        if len(chain) == 1:
            return self.run_pipeline(
                pipeline_name,
                node_name,
                start_date,
                end_date,
                model_version,
                hyperparams,
                execution_mode,
                node_names=node_names,
            )

        logger.info("Pipeline chain resolved: {}", " → ".join(chain))
        self._check_chain_dates(chain, start_date, end_date)

        last_result = PipelineRunResult(pipeline=pipeline_name)
        for step, current_pipeline in enumerate(chain, 1):
            is_target = current_pipeline == pipeline_name

            action = self._chain_step_action(current_pipeline, pipeline_name, start_date, end_date)
            if action == "reuse":
                logger.info(
                    "[{}/{}] Reusing materialized '{}' (skip, up-to-date)",
                    step,
                    len(chain),
                    current_pipeline,
                )
                self.reused_pipelines.append(current_pipeline)
                continue

            logger.info("[{}/{}] Running pipeline '{}'", step, len(chain), current_pipeline)
            try:
                last_result = self.run_pipeline(
                    pipeline_name=current_pipeline,
                    node_name=None,
                    start_date=start_date,
                    end_date=end_date,
                    model_version=model_version if is_target else None,
                    hyperparams=hyperparams if is_target else None,
                    execution_mode=execution_mode,
                )
            except Exception as e:
                raise ChainExecutionError(
                    failed_pipeline=current_pipeline,
                    step=step,
                    total=len(chain),
                    cancelled=chain[step:],
                    cause=e,
                ) from e

            if last_result.ok:
                logger.info("Pipeline '{}' completed successfully", current_pipeline)
            else:
                logger.warning(
                    "Pipeline '{}' finished with status '{}'",
                    current_pipeline,
                    last_result.status.value,
                )

            if not is_target:
                self._enforce_chain_step_outcome(
                    last_result, step=step, chain=chain, pipeline=current_pipeline
                )

        last_result.reused_pipelines = list(self.reused_pipelines)
        return last_result

    def _check_chain_dates(
        self, chain: List[str], start_date: Optional[str], end_date: Optional[str]
    ) -> None:
        """Refuse the chain before step 1 when any pipeline in it lacks its dates.

        Otherwise the upstream pipelines run (and write their outputs) and the chain
        fails later, at the first pipeline that needs a date window."""
        eff_start, eff_end = self._effective_dates(start_date, end_date)
        for name in chain:
            pipeline = self.batch_executor.get_pipeline_config(name)
            if pipeline.get("type", PipelineType.BATCH.value) == PipelineType.STREAMING.value:
                continue
            PipelineValidator.validate_required_params(
                name,
                eff_start,
                eff_end,
                None,
                None,
                requires_dates=pipeline.get("requires_dates", True),
            )

    def _enforce_chain_step_outcome(
        self,
        result: PipelineRunResult,
        *,
        step: int,
        chain: List[str],
        pipeline: str,
    ) -> None:
        """Decide whether an unsuccessful *ancestor* step lets the chain go on."""
        if result.ok or result.status is RunStatus.RUNNING:
            return

        blocked = ", ".join(sorted(result.gate_blocked)) or "-"
        skipped = ", ".join(sorted(result.skipped)) or "-"
        detail = (
            f"upstream pipeline '{pipeline}' did not refresh its outputs "
            f"(status={result.status.value}, gate-blocked nodes: {blocked}, "
            f"skipped nodes: {skipped})"
        )
        cancelled = chain[step:]

        if self.settings.chain_on_gate_blocked == CHAIN_ON_GATE_BLOCKED_CONTINUE:
            logger.warning(
                "{}. chain.on_gate_blocked=continue, so {} will run on whatever "
                "an earlier run left on disk: {}",
                detail,
                "the remaining pipeline(s)" if cancelled else "the chain",
                cancelled or "-",
            )
            return

        raise ChainExecutionError(
            failed_pipeline=pipeline,
            step=step,
            total=len(chain),
            cancelled=cancelled,
            cause=ChainStepNotRefreshedError(detail),
        )

    def _reuse_enabled_for(self, pipeline_cfg: Any) -> bool:
        """Whether chain reuse is enabled for a given ancestor pipeline."""
        if self._force_rerun_all:
            return False
        per_pipeline = self._get_pipeline_field(pipeline_cfg, "reuse_if_materialized")
        if per_pipeline is False:
            return False
        if self._force_reuse:
            return True
        if per_pipeline is True:
            return True
        return self._reuse_materialized_global

    @staticmethod
    def _get_pipeline_field(pipeline_cfg: Any, field: str) -> Any:
        """Read a field from a pipeline config (dict or schema), None if absent."""
        if isinstance(pipeline_cfg, dict):
            return pipeline_cfg.get(field)
        return getattr(pipeline_cfg, field, None)

    def _pipeline_is_up_to_date(
        self, pipeline_name: str, start_date: Optional[str], end_date: Optional[str]
    ) -> bool:
        """True if *pipeline_name* can be safely skipped as already materialized."""
        try:
            pipeline = self.batch_executor.get_pipeline_config(pipeline_name)
        except Exception:  # noqa: BLE001 — falls back: the executor records the failure and goes on
            return False

        if not self._is_skip_eligible(pipeline):
            return False

        state = self._load_chain_state(pipeline_name)

        if pipeline.get("requires_dates", True):
            if not state:
                return False
            eff_start, eff_end = self._effective_dates(start_date, end_date)
            if state.get("start_date") != eff_start or state.get("end_date") != eff_end:
                return False

        if not self._provenance_still_matches(pipeline_name, state):
            return False

        out_keys = self._resolve_pipeline_output_keys(pipeline)
        if not out_keys:
            return False  # nothing to verify → re-run

        env = self._pipeline_env()
        output_manager = self.batch_executor.output_manager

        for out_key in out_keys:
            if not output_manager.is_output_materialized(out_key, env):
                return False

        if self._staleness_check:
            newest_input = self._max_pipeline_input_mtime(pipeline)
            if newest_input is not None:
                oldest_output = self._min_pipeline_output_mtime(out_keys, env)
                if oldest_output is None or oldest_output < newest_input:
                    return False

        return True

    def _provenance_still_matches(
        self, pipeline_name: str, state: Optional[Dict[str, Any]]
    ) -> bool:
        """Whether the recorded outputs were produced by today's config and code."""
        if state is None:
            logger.info(
                "Not reusing '{}': no chain-state marker records what produced its outputs.",
                pipeline_name,
            )
            return False

        for label, recorded, current in (
            ("configuration", state.get("config_fingerprint"), self._config_fingerprint()),
            ("node code", state.get("code_fingerprint"), self._code_fingerprint(pipeline_name)),
        ):
            if recorded is None:
                logger.info(
                    "Not reusing '{}': its chain-state marker records no {} fingerprint. "
                    "Re-running once will record one.",
                    pipeline_name,
                    label,
                )
                return False
            if current is None or current != recorded:
                logger.info(
                    "Not reusing '{}': its {} changed since those outputs were written.",
                    pipeline_name,
                    label,
                )
                return False
        return True

    def _is_skip_eligible(self, pipeline: Dict[str, Any]) -> bool:
        """Guard rails: only plain batch pipelines whose outputs all overwrite."""
        pipeline_type = pipeline.get("type", PipelineType.BATCH.value)
        type_value = getattr(pipeline_type, "value", pipeline_type)
        if type_value != PipelineType.BATCH.value:
            return False

        output_config = getattr(self.context, "output_config", {}) or {}
        for out_key in self._resolve_pipeline_output_keys(pipeline):
            cfg = output_config.get(out_key, {}) or {}
            write_mode = cfg.get("write_mode", WriteMode.OVERWRITE.value)
            if getattr(write_mode, "value", write_mode) != WriteMode.OVERWRITE.value:
                return False
        return True

    def _resolve_pipeline_output_keys(self, pipeline: Dict[str, Any]) -> List[str]:
        """All output dataset keys declared across a pipeline's nodes."""
        nodes_config = getattr(self.context, "nodes_config", {}) or {}
        out_keys: List[str] = []
        seen: set = set()
        for node_name in extract_pipeline_nodes(pipeline):
            node_cfg = nodes_config.get(node_name, {}) or {}
            raw_out = node_cfg.get("output", [])
            if isinstance(raw_out, str):
                raw_out = [raw_out]
            elif isinstance(raw_out, dict):
                raw_out = list(raw_out.values())
            for key in raw_out or []:
                if isinstance(key, str) and key not in seen:
                    seen.add(key)
                    out_keys.append(key)
        return out_keys

    def _max_pipeline_input_mtime(self, pipeline: Dict[str, Any]) -> Optional[float]:
        """Newest input mtime across all nodes of a pipeline (None if no signal)."""
        nodes_config = getattr(self.context, "nodes_config", {}) or {}
        input_loader = self.batch_executor.input_loader
        newest: Optional[float] = None
        for node_name in extract_pipeline_nodes(pipeline):
            node_cfg = nodes_config.get(node_name, {}) or {}
            mtime = input_loader.max_input_mtime(node_cfg)
            if mtime is not None and (newest is None or mtime > newest):
                newest = mtime
        return newest

    def _min_pipeline_output_mtime(
        self, out_keys: List[str], env: Optional[str]
    ) -> Optional[float]:
        """Oldest output mtime across a pipeline's outputs (None if any missing)."""
        output_manager = self.batch_executor.output_manager
        oldest: Optional[float] = None
        for out_key in out_keys:
            mtime = output_manager.output_mtime(out_key, env)
            if mtime is None:
                return None
            if oldest is None or mtime < oldest:
                oldest = mtime
        return oldest

    def _pipeline_env(self) -> Optional[str]:
        """Resolve the active environment name for output-path resolution."""
        return self.settings.env

    def _chain_state_path(self, pipeline_name: str) -> Path:
        """Chain-state path for this pipeline.

        ``self.settings.chain_state_dir`` is already fully resolved and
        environment-scoped (``CoreSettings._resolve_scoped_dir``), so this
        just appends the pipeline's file name.
        """
        safe_name = pipeline_name.replace("/", "_")
        return Path(self.settings.chain_state_dir) / f"{safe_name}.json"

    def _effective_dates(
        self, start_date: Optional[str], end_date: Optional[str]
    ) -> Tuple[Optional[str], Optional[str]]:
        """Dates as the executor resolves them (explicit args, else global settings)."""
        eff_start = start_date or self.settings.start_date
        eff_end = end_date or self.settings.end_date
        return (
            str(eff_start) if eff_start is not None else None,
            str(eff_end) if eff_end is not None else None,
        )

    def _config_fingerprint(self) -> Optional[str]:
        """Hash of the five config documents, or None if it cannot be computed."""
        try:
            from ducta.core.certificate import config_fingerprint

            return config_fingerprint(self.context)
        except Exception as e:  # noqa: BLE001 — bookkeeping must never break a run
            logger.debug("Could not fingerprint the configuration: {}", e)
            return None

    def _code_fingerprint(self, pipeline_name: str) -> Optional[str]:
        """SHA-256 over the source of the modules backing a pipeline's nodes."""
        try:
            import hashlib
            import importlib.util

            nodes_config = getattr(self.context, "nodes_config", {}) or {}
            pipeline = self.batch_executor.get_pipeline_config(pipeline_name)
            modules = {
                (nodes_config.get(node) or {}).get("module")
                for node in extract_pipeline_nodes(pipeline)
            }
            modules.discard(None)
            if not modules:
                # Declarative nodes only (an ingestion): no code of the project's to
                # change. A fixed value, so the marker can vouch for it (None would make
                # every later run refuse to reuse it).
                return NO_NODE_CODE

            loader = self.batch_executor.node_executor._function_loader
            importer = loader.secure_importer
            search_paths = [str(path) for path in loader._gather_search_paths()]

            digest = hashlib.sha256()
            hashed_any = False
            with importer.temporary_sys_path(search_paths):
                for module_path in sorted(str(m) for m in modules):
                    spec = importlib.util.find_spec(str(module_path))
                    origin = getattr(spec, "origin", None) if spec else None
                    if not origin:
                        return None
                    source = Path(origin)
                    if not source.is_file():
                        return None

                    digest.update(str(module_path).encode("utf-8"))
                    digest.update(b"\0")
                    digest.update(source.read_bytes())
                    digest.update(b"\0")
                    hashed_any = True
            return f"sha256:{digest.hexdigest()}" if hashed_any else None
        except Exception as e:  # noqa: BLE001 — bookkeeping must never break a run
            logger.debug("Could not fingerprint node code for '{}': {}", pipeline_name, e)
            return None

    def _record_chain_state(
        self,
        pipeline_name: str,
        pipeline_type: Any,
        start_date: Optional[str],
        end_date: Optional[str],
    ) -> None:
        """Persist the date range a successful full-pipeline run used. Best-effort."""
        type_value = getattr(pipeline_type, "value", pipeline_type)
        if type_value != PipelineType.BATCH.value:
            return  # only batch pipelines are ever skip-eligible
        try:
            from datetime import datetime, timezone

            eff_start, eff_end = self._effective_dates(start_date, end_date)
            path = self._chain_state_path(pipeline_name)
            # Whole or not at all: a half-written marker would be read as "no marker".
            atomic_write_text(
                path,
                json.dumps(
                    {
                        "pipeline": pipeline_name,
                        "start_date": eff_start,
                        "end_date": eff_end,
                        "recorded_at": datetime.now(timezone.utc).isoformat(),
                        # What produced these outputs, so a later run can tell
                        # whether reusing them still means the same thing.
                        "config_fingerprint": self._config_fingerprint(),
                        "code_fingerprint": self._code_fingerprint(pipeline_name),
                    },
                    indent=2,
                ),
            )
        except Exception as e:  # noqa: BLE001 — bookkeeping must never break a run
            logger.debug("Could not record chain state for '{}': {}", pipeline_name, e)

    def _load_chain_state(self, pipeline_name: str) -> Optional[Dict[str, Any]]:
        """Read the chain-state marker for a pipeline; None when absent/corrupt."""
        try:
            path = self._chain_state_path(pipeline_name)
            if not path.exists():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:  # noqa: BLE001
            return None
