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

StreamingExecutor: streaming pipelines and their resource-conflict checks.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from typing import Any, Callable, Dict, List, Optional, Set

from loguru import logger  # type: ignore

from ducta.core.executors.base import BaseExecutor
from ducta.core.settings import CoreSettings
from ducta.core.utils import extract_pipeline_nodes
from ducta.setting.contexts import Context
from ducta.stream.pipeline_manager import StreamingPipelineManager


def record_stream_outcome(context: Any, event: Dict[str, Any]) -> None:
    """Each stream node's outcome, in the run's ledger: its certificate shows it.

    Shared by the streaming and the hybrid executors (a hybrid run's stream phase
    used to be missing from its certificate).
    """
    from ducta.core.ledger import ledger_for

    ledger = ledger_for(context)
    start, end = event.get("start_time"), event.get("end_time")
    duration = float(end - start) if isinstance(start, (int, float)) and end else 0.0
    statuses = {"failed": "failed", "skipped": "skipped"}
    for name, node in (event.get("nodes") or {}).items():
        sink = node.get("sink")
        ledger.record_node(
            name,
            statuses.get(str(node.get("state")), "success"),
            duration_seconds=duration,
            outputs=[sink] if sink else [],
            error=node.get("error"),
            node_type="stream",
            stream={
                "state": node.get("state"),
                "totals": node.get("totals"),
                **(node.get("journal") or {}),
            },
        )
    fingerprint_stream_sinks(context, event)


#: Sinks that are a table or files at a path, which a fingerprint can read back.
_FILE_SINK_FORMATS = frozenset({"delta", "parquet", "json", "csv", "orc"})


def fingerprint_stream_sinks(context: Any, event: Dict[str, Any]) -> None:
    """Put what each stream sink holds when its run ended into the run's evidence.

    A batch write is fingerprinted as it happens; a stream sink never was, so a
    hybrid or streaming certificate listed the batch tables and not the one table
    the stream produced, and still read ``evidence_complete: true``. The sink is read
    back once, at the end (a Delta table by its commit version, not by scanning its
    history). A sink that cannot be read is a gap in the evidence, not a silent
    omission. Kafka, console and other non-file sinks have nothing to read back.
    """
    from ducta.core.ledger import ledger_for
    from ducta.gate.context_manager import ContextManager
    from ducta.stream.query_manager import single_spec

    manager = ContextManager(context)
    if not manager.get_nested("global_config.enable_data_fingerprinting", True):
        return
    ledger = ledger_for(context)
    nodes_config = getattr(context, "nodes_config", None) or {}
    for name, node in (event.get("nodes") or {}).items():
        if str(node.get("state")) in ("failed", "skipped"):
            continue
        spec = single_spec(nodes_config.get(name) or {}, "output")
        if not isinstance(spec, dict):
            continue
        fmt = str(getattr(spec.get("format"), "value", spec.get("format")) or "").lower()
        path = spec.get("path")
        if fmt not in _FILE_SINK_FORMATS or not isinstance(path, str) or not path:
            continue
        key = f"stream.{name}"
        try:
            from ducta.gate.fingerprinting import compute_fingerprint, delta_identity

            spark = manager.get_spark()
            if spark is None:
                raise RuntimeError("the Spark session is already gone")
            frame = spark.read.format(fmt).load(path)
            delta = delta_identity(spark, path) if fmt == "delta" else None
            fingerprint = compute_fingerprint(
                manager, key=key, identifier=path, dataframe=frame, delta=delta
            )
            fingerprint.details.update({"scope": "stream sink at the end of the run"})
            store = manager.get_or_create_dict("_output_fingerprints")
            if store is None:
                raise RuntimeError("the run context cannot hold it")
            store[key] = fingerprint.to_dict()
        except Exception as error:  # noqa: BLE001 — evidence is best-effort, and says so
            ledger.note_gap(f"stream sink fingerprint for '{name}': {error}")


class StreamingExecutor(BaseExecutor):
    """Executor for streaming pipelines."""

    def __init__(self, context: Context, settings: Optional[CoreSettings] = None):
        super().__init__(context, settings=settings)
        max_streaming_pipelines = self.settings.max_streaming_pipelines
        self._max_streaming_pipelines = max_streaming_pipelines
        self._exit_stack = ExitStack()
        self._active_execution_id: Optional[str] = None
        #: Called with a stream's ``finished`` event once its outcome is in the ledger;
        #: the facade seals an asynchronous run's certificate from it.
        self.on_finished: Optional[Callable[[Dict[str, Any]], None]] = None
        #: Callables also told about every live stream event (the API's alerts).
        self.event_listeners: List[Callable[[Dict[str, Any]], None]] = []
        self.streaming_manager = self._new_manager()

    def _new_manager(self) -> StreamingPipelineManager:
        manager = StreamingPipelineManager(self.context, self._max_streaming_pipelines)
        manager.add_listener(self._on_stream_event)
        return manager

    def _on_stream_event(self, event: Dict[str, Any]) -> None:
        if event.get("kind") == "finished":
            self._record_stream_outcome(event)
            if self.on_finished is not None:
                self.on_finished(event)
        for listener in list(self.event_listeners):
            try:
                listener(event)
            except Exception as e:  # noqa: BLE001 - a listener never breaks a stream
                logger.warning("Stream event listener failed: {}", e)

    def _record_stream_outcome(self, event: Dict[str, Any]) -> None:
        record_stream_outcome(self.context, event)

    def execute(
        self,
        pipeline_name: str,
        execution_mode: Optional[str] = "async",
        run_id: Optional[str] = None,
    ) -> str:
        self._mlops_pipeline_name = pipeline_name
        self.node_executor.pipeline_name = pipeline_name
        logger.info("Executing streaming pipeline: {}", pipeline_name)

        self._ensure_manager()
        pipeline = self.get_pipeline_config(pipeline_name)
        # Definitions, not status snapshots: the snapshots do not carry them.
        running_pipelines = [
            {"pipeline_config": cfg} for cfg in self.streaming_manager.running_pipeline_configs()
        ]
        conflicts = self._check_resource_conflicts(pipeline, running_pipelines)

        if conflicts:
            logger.warning("Potential resource conflicts detected: {}", conflicts)

        if self._mlflow_enabled and self._mlflow_tracker:
            try:
                run_ctx = self._mlflow_tracker.start_pipeline_run(
                    pipeline_name=pipeline_name,
                    parameters={"execution_mode": execution_mode},
                    tags={"pipeline_type": "streaming", "executor": "StreamingExecutor"},
                )
                run_id = self._exit_stack.enter_context(run_ctx)
                logger.info("Streaming pipeline tracked in MLflow (run_id: {})", run_id)
            except Exception as e:  # noqa: BLE001 — logged: the executor records the failure and goes on
                logger.warning("Failed to start MLflow run for streaming: {}", e)

        execution_id = self.streaming_manager.start_pipeline(pipeline_name, pipeline, run_id=run_id)
        self._active_execution_id = execution_id

        logger.info(
            "Streaming pipeline '{}' started with execution_id: {}",
            pipeline_name,
            execution_id,
        )

        if execution_mode == "sync":
            self._wait_for_streaming_pipeline(execution_id)
            self.shutdown()

        return execution_id

    def _ensure_manager(self) -> None:
        """Replace a manager that a previous run shut down (a synchronous run
        ends with :meth:`shutdown`), so the executor can run again."""
        if getattr(self.streaming_manager, "is_shut_down", False):
            self.streaming_manager = self._new_manager()

    @property
    def active_execution_id(self) -> Optional[str]:
        """Return the ID of the current (or last) streaming execution."""
        return self._active_execution_id

    def shutdown(self) -> None:
        """Shutdown streaming executor and close MLflow run."""
        try:
            self._exit_stack.close()
            logger.info("Streaming pipeline MLflow run closed")
        except Exception as e:  # noqa: BLE001 — logged: the executor records the failure and goes on
            logger.warning("Failed to close MLflow run for streaming: {}", e)

        if hasattr(self.streaming_manager, "shutdown"):
            self.streaming_manager.shutdown()

    def _check_resource_conflicts(
        self, pipeline: Dict[str, Any], running_pipelines: List[Dict[str, Any]]
    ) -> List[str]:
        """Check resource conflicts with running pipelines."""
        conflicts = []
        current_resources = self._extract_pipeline_resources(pipeline)

        for running in running_pipelines:
            # `list_running_pipelines()` returns status snapshots, which carry the
            # pipeline definition under "pipeline_config" and have no top-level
            # "nodes" key. Passing the snapshot itself yielded no nodes, so every
            # resource set came back empty and this check never once reported a
            # conflict.
            running_resources = self._extract_pipeline_resources(
                running.get("pipeline_config") or {}
            )

            common_topics = current_resources["kafka_topics"] & running_resources["kafka_topics"]
            if common_topics:
                conflicts.append(f"Kafka topic conflict: topics {', '.join(common_topics)}")

            common_paths = current_resources["file_paths"] & running_resources["file_paths"]
            if common_paths:
                conflicts.append(f"File path conflict: paths {', '.join(common_paths)}")

            common_tables = current_resources["delta_tables"] & running_resources["delta_tables"]
            if common_tables:
                conflicts.append(f"Delta table conflict: tables {', '.join(common_tables)}")

        return conflicts

    def _add_kafka_from_subscribe(
        self, resources: Dict[str, Set[str]], subscribe_value: Any
    ) -> None:
        if isinstance(subscribe_value, str):
            topics = [t.strip() for t in subscribe_value.split(",") if t.strip()]
        elif isinstance(subscribe_value, (list, tuple, set)):
            topics = [str(t).strip() for t in subscribe_value if str(t).strip()]
        else:
            topics = []
        for t in topics:
            resources["kafka_topics"].add(t)

    def _add_kafka_from_assign(self, resources: Dict[str, Set[str]], assign_value: Any) -> None:
        try:
            mapping = json.loads(assign_value) if isinstance(assign_value, str) else assign_value
            if isinstance(mapping, dict):
                for t in mapping.keys():
                    resources["kafka_topics"].add(t)
        except Exception:  # noqa: BLE001 — ignored: the executor records the failure and goes on
            pass

    def _add_kafka_from_opts(self, resources: Dict[str, Set[str]], opts: Dict[str, Any]) -> None:
        if not opts:
            return
        if "subscribe" in opts:
            self._add_kafka_from_subscribe(resources, opts["subscribe"])
            return
        if "assign" in opts:
            self._add_kafka_from_assign(resources, opts["assign"])
            return
        if "subscribePattern" in opts:
            pattern = str(opts["subscribePattern"]).strip()
            if pattern:
                resources["kafka_topics"].add(f"pattern:{pattern}")

    def _extract_path_from_config(self, cfg: Dict[str, Any]) -> Optional[str]:
        path = cfg.get("path")
        if path:
            return str(path)
        opts = cfg.get("options", {}) or {}
        return opts.get("path")

    def _process_input_config(
        self, resources: Dict[str, Set[str]], node_cfg: Dict[str, Any]
    ) -> None:
        input_config = node_cfg.get("input", {}) or {}
        input_format = (input_config.get("format") or "").lower()
        if input_format == "kafka":
            self._add_kafka_from_opts(resources, input_config.get("options", {}) or {})
            return
        if input_format == "file_stream":
            path = self._extract_path_from_config(input_config)
            if path:
                resources["file_paths"].add(path)
            return
        if input_format in ("delta_stream", "delta"):
            path = self._extract_path_from_config(input_config)
            if path:
                resources["delta_tables"].add(path)

    def _process_output_config(
        self, resources: Dict[str, Set[str]], node_cfg: Dict[str, Any]
    ) -> None:
        output_config = node_cfg.get("output", {}) or {}
        output_format = (output_config.get("format") or "").lower()
        if output_format == "kafka":
            opar = output_config.get("options", {}) or {}
            topic = opar.get("topic") or opar.get("kafka.topic")
            if topic:
                resources["kafka_topics"].add(str(topic))
            return
        if output_format == "delta":
            out_path = self._extract_path_from_config(output_config)
            if out_path:
                resources["delta_tables"].add(out_path)

    def _extract_pipeline_resources(self, pipeline: Dict[str, Any]) -> Dict[str, Set[str]]:
        """Extract critical resources from pipeline configuration."""
        resources: Dict[str, Set[str]] = {
            "kafka_topics": set(),
            "file_paths": set(),
            "delta_tables": set(),
        }

        pipeline_nodes = extract_pipeline_nodes(pipeline)
        for node_name in pipeline_nodes:
            node_config = self.context.nodes_config.get(node_name, {}) or {}
            self._process_input_config(resources, node_config)
            self._process_output_config(resources, node_config)

        return resources

    def _wait_for_streaming_pipeline(
        self, execution_id: str, timeout_seconds: Optional[int] = None
    ) -> None:
        """Wait for streaming pipeline to reach a terminal state.

        Without *timeout_seconds* it waits as long as the queries run: a
        continuous stream is meant to, and ``execution_timeout_seconds`` bounds
        batch work, not a stream (stopping it silently after an hour is what the
        server-side run used to do). Cancelling the run stops the pipeline, which
        ends the wait.
        """
        timeout = float(timeout_seconds) if timeout_seconds is not None else None
        self.streaming_manager.wait_for_pipeline_done(execution_id, timeout=timeout)
