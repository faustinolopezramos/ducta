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

Control of running streams: startup, status, stop, restart a node, register transforms.
A mixin of :class:`~ducta.core.executors.facade.PipelineExecutor`.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional, TypeVar

from loguru import logger  # type: ignore

from ducta.core.errors import ConfigurationError, PipelineNotFoundError
from ducta.core.executors._executor_state import _ExecutorState

T = TypeVar("T")

#: The pipeline types the stream commands run: the others have no stream to start.
STREAM_PIPELINE_TYPES = ("streaming", "hybrid")


def require_streaming_pipeline(context: Any, pipeline_name: str) -> None:
    """Refuse *pipeline_name* unless it is a streaming or hybrid pipeline.

    ``ducta stream run`` on a batch pipeline went through the generic run: it wrote every
    layer, sealed a success certificate, and only then said "started no queries".
    """
    pipelines = getattr(context, "pipelines_config", None) or {}
    if pipeline_name not in pipelines:
        raise PipelineNotFoundError(pipeline_name, list(pipelines))
    raw = (pipelines[pipeline_name] or {}).get("type") or "batch"
    kind = str(getattr(raw, "value", raw))  # the PipelineType enum, or its text
    if kind not in STREAM_PIPELINE_TYPES:
        raise ConfigurationError(
            f"Pipeline '{pipeline_name}' is a {kind} pipeline: the stream commands are for "
            f"streaming and hybrid pipelines. Run it with `ducta start -p {pipeline_name}`.",
            pipeline=pipeline_name,
        )


class _StreamingControlMixin(_ExecutorState):
    """Control of running streams: status, stop, restart a node, register transforms."""

    def wait_for_streaming_startup(
        self, execution_id: str, timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        """Block until the startup pass finishes, then report what actually ran."""
        report: Dict[str, Any] = {"started": [], "skipped": {}, "failed": {}, "status": "unknown"}
        if not execution_id:
            return report
        try:
            manager = self.streaming_executor.streaming_manager
            manager.wait_for_pipeline_started(execution_id, timeout=timeout)
            status = manager.get_pipeline_status(execution_id) or {}
            report["started"] = sorted(status.get("query_statuses") or {})
            report["skipped"] = dict(status.get("skipped_nodes") or {})
            report["failed"] = dict(status.get("failed_nodes") or {})
            report["status"] = str(status.get("status") or "unknown")
        except Exception as e:  # noqa: BLE001 — reporting must not break the run
            logger.debug("Could not read streaming startup status: {}", e)
        return report

    def get_active_streaming_execution_id(self) -> Optional[str]:
        """Return the internal execution_id of the running streaming pipeline."""
        if self._streaming_executor is None:
            return None

        stored_id = self.streaming_executor.active_execution_id
        if stored_id:
            return stored_id

        try:
            running = self._streaming_executor.streaming_manager.list_running_pipelines()
            if running:
                return running[0].get("execution_id")
        except Exception:  # noqa: BLE001 — ignored: the executor records the failure and goes on
            pass
        return None

    @staticmethod
    def _safe_streaming(fn: Callable[[], T], default: T) -> T:
        """Call ``fn()``, returning ``default`` if the streaming manager raises."""
        try:
            return fn()
        except Exception:  # noqa: BLE001 — falls back: the executor records the failure and goes on
            return default

    def _streaming_manager_for(self, execution_id: str) -> Any:
        """The streaming manager that owns ``execution_id``: the hybrid executor's when it
        started it (the streaming phase of a hybrid run), else the streaming executor's."""
        hybrid_manager = getattr(self._hybrid_executor, "streaming_manager", None)
        if hybrid_manager is not None and self._safe_streaming(
            lambda: hybrid_manager.has_execution(execution_id), False
        ):
            return hybrid_manager
        return self.streaming_executor.streaming_manager

    def get_streaming_pipeline_status(self, execution_id: str) -> Dict[str, Any]:
        """Return status info for a streaming pipeline execution."""
        return self._safe_streaming(
            lambda: self._streaming_manager_for(execution_id).get_pipeline_status(execution_id)
            or {},
            {},
        )

    def wait_for_streaming_done(self, execution_id: str, timeout: Optional[float] = None) -> bool:
        """Wait until the stream's execution has ended and told its listeners.

        Its queries can all have ended a moment before the manager closes the
        execution (and, through its ``finished`` event, seals the run certificate):
        a caller that leaves in between leaves a run with no certificate.
        """
        return self._safe_streaming(
            lambda: bool(
                self._streaming_manager_for(execution_id).wait_for_pipeline_done(
                    execution_id, timeout=timeout
                )
            ),
            False,
        )

    def streaming_snapshot(self) -> List[Dict[str, Any]]:
        """Status of every pipeline this engine has streamed, in whatever state — from
        the streaming executor and the hybrid one, each of which keeps its own
        queries. Neither is created just to be asked: an engine that never streamed
        has nothing to say."""
        snapshot: List[Dict[str, Any]] = []
        for executor in (self._streaming_executor, self._hybrid_executor):
            manager = getattr(executor, "streaming_manager", None)
            if manager is not None:
                snapshot.extend(self._safe_streaming(manager.list_pipelines, []))
        return snapshot

    def list_streaming_pipelines(self) -> List[Dict[str, Any]]:
        """List running streaming pipelines."""
        return self._safe_streaming(
            lambda: self.streaming_executor.streaming_manager.list_running_pipelines(), []
        )

    def stop_streaming_pipeline(
        self, execution_id: str, graceful: bool = True, timeout_seconds: float = 30.0
    ) -> bool:
        """Stop a running streaming pipeline, waiting up to *timeout_seconds* per query."""
        return self._safe_streaming(
            lambda: self._streaming_manager_for(execution_id).stop_pipeline(
                execution_id, graceful, timeout_seconds
            ),
            False,
        )

    def restart_streaming_node(self, execution_id: str, node_name: str) -> bool:
        """Restart a specific node in a running streaming pipeline.

        The execution belongs to whichever executor started it (a streaming run, or the
        streaming phase of a hybrid one); neither is created just to be asked.
        """
        for executor in (self._streaming_executor, self._hybrid_executor):
            manager = getattr(executor, "streaming_manager", None)
            if manager is not None and manager.has_execution(execution_id):
                return self._safe_streaming(
                    # _safe_streaming calls the lambda right away, inside this iteration.
                    lambda: bool(manager.restart_node(execution_id, node_name)),  # noqa: B023
                    False,
                )
        return False

    def run_streaming_pipeline(
        self,
        pipeline_name: str,
        mode: str = "async",
        model_version: Optional[str] = None,
        hyperparams: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Execute a streaming pipeline (convenience wrapper for CLI); a batch or ML
        pipeline is refused before anything runs."""
        require_streaming_pipeline(self.context, pipeline_name)
        execution_mode = "sync" if mode == "sync" else "async"
        result = self.run_pipeline(
            pipeline_name=pipeline_name,
            model_version=model_version,
            hyperparams=hyperparams,
            execution_mode=execution_mode,
        )
        ids = result.streaming_execution_ids
        return ids[0] if ids else ""

    def register_streaming_transforms(self, module_paths: List[str]) -> None:
        """Import Python modules and call register_transforms(registry) on each."""
        import importlib
        import sys

        cwd = os.getcwd()
        if cwd not in sys.path:
            sys.path.insert(0, cwd)

        registry = self.streaming_executor.streaming_manager.query_manager.transformation_registry
        for module_path in module_paths:
            try:
                module = importlib.import_module(module_path)
                if hasattr(module, "register_transforms") and callable(module.register_transforms):
                    module.register_transforms(registry)
                    logger.info("Registered transforms from module: {}", module_path)
                else:
                    logger.info(
                        "Imported module '{}' (no register_transforms function found — "
                        "relying on import-time registration)",
                        module_path,
                    )
            except ImportError as e:
                raise RuntimeError(
                    f"Cannot import transforms module '{module_path}': {e}. "
                    f"Ensure the module is on PYTHONPATH or run from the directory "
                    f"that contains it."
                ) from e

    def get_running_execution_ids(self) -> List[str]:
        """Running execution IDs of the streaming executor and the hybrid one (the
        streaming phase of a hybrid run); neither is created just to be asked."""
        ids: List[str] = []
        for executor in (self._streaming_executor, self._hybrid_executor):
            manager = getattr(executor, "streaming_manager", None)
            if manager is None:
                continue
            running: List[Dict[str, Any]] = self._safe_streaming(manager.list_running_pipelines, [])
            for pipeline in running:
                execution_id = pipeline.get("execution_id")
                if execution_id and execution_id not in ids:
                    ids.append(execution_id)
        return ids
