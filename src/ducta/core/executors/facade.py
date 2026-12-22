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

PipelineExecutor: the public facade that picks an executor, runs chains and emits certificates.
"""

from __future__ import annotations

import gc
import threading
from typing import Any, Dict, List, Optional, Tuple, TypeVar

from loguru import logger  # type: ignore

from ducta.core.context_utils import get_context_value, set_context_value
from ducta.core.errors import (
    PipelineExecutionError,
    PreflightError,
)
from ducta.core.executors.batch import BatchExecutor
from ducta.core.executors.chain import _ChainMixin
from ducta.core.executors.hybrid import HybridExecutor
from ducta.core.executors.retrain import _RetrainMixin
from ducta.core.executors.streaming import StreamingExecutor
from ducta.core.executors.streaming_control import _StreamingControlMixin
from ducta.core.ledger import RETRAIN_ATTR, RunLedger
from ducta.core.pipeline_validator import PipelineValidator
from ducta.core.results import PipelineRunResult, RunStatus
from ducta.core.run_lock import RunLock, RunLockSettings, output_keys
from ducta.core.settings import EVIDENCE_SIGNED, CoreSettings
from ducta.core.utils import extract_pipeline_nodes
from ducta.setting.contexts import Context
from ducta.stream.constants import PipelineType

T = TypeVar("T")


def _failed_stream_nodes(event: Dict[str, Any]) -> Dict[str, str]:
    """The nodes of a ``finished`` event that failed (start failure or gave up)."""
    failed: Dict[str, str] = {}
    for name, node in (event.get("nodes") or {}).items():
        if isinstance(node, dict) and node.get("state") == "failed":
            failed[str(name)] = str(node.get("error") or "failed")
    return failed


def _stream_succeeded(event: Dict[str, Any]) -> bool:
    """Whether a stream's ``finished`` event is a success.

    It ended or was stopped, and none of its nodes failed: a stop used to turn a
    pipeline whose node had given up after its restarts into a "success".
    """
    if str(event.get("status") or "error") not in ("completed", "stopped"):
        return False
    return not _failed_stream_nodes(event)


def _stream_error(event: Dict[str, Any]) -> Optional[str]:
    """The error a stream's certificate carries: the event's, else its failed nodes'."""
    if event.get("error"):
        return str(event["error"])
    failed = _failed_stream_nodes(event)
    if not failed:
        return None
    return "; ".join(f"node '{name}' failed: {why}" for name, why in sorted(failed.items()))


class PipelineExecutor(_RetrainMixin, _StreamingControlMixin, _ChainMixin):
    """Orchestrator that delegates to specialized executors."""

    def __init__(
        self,
        context: Context,
        settings: Optional[CoreSettings] = None,
    ):
        self.context = context
        # Resolved once and handed to every sub-executor, so the facade and the
        # executors it builds can never disagree about the configuration.
        self.settings = settings or CoreSettings.from_context(context)
        self._batch_executor: Optional[BatchExecutor] = None
        self._streaming_executor: Optional[StreamingExecutor] = None
        self._hybrid_executor: Optional[HybridExecutor] = None
        self._reuse_materialized_global = self.settings.chain_reuse_materialized
        self._staleness_check = self.settings.chain_staleness_check
        self._force_reuse = False
        self._force_rerun_all = False
        self.reused_pipelines: List[str] = []
        #: Asynchronous streaming runs still running: run_id -> (pipeline, started_at).
        #: Their certificate is sealed when the stream's ``finished`` event arrives.
        self._async_stream_runs: Dict[str, Tuple[str, Any]] = {}
        #: Asynchronous hybrid runs whose stream phase may outlive run_pipeline:
        #: run_id -> {"state": "running" | "deferred", "event", "pipeline", ...}.
        #: Guarded by the lock: the stream's finished event comes from another thread.
        self._hybrid_runs: Dict[str, Dict[str, Any]] = {}
        self._hybrid_lock = threading.Lock()
        #: Run locks held past run_pipeline: an asynchronous stream, or a hybrid run
        #: whose stream phase is still writing. Released when its certificate is sealed.
        self._stream_locks: Dict[str, RunLock] = {}

    @property
    def batch_executor(self) -> BatchExecutor:
        """Lazy initialization of BatchExecutor."""
        if self._batch_executor is None:
            self._batch_executor = BatchExecutor(self.context, settings=self.settings)
        return self._batch_executor

    @property
    def streaming_executor(self) -> StreamingExecutor:
        """Lazy initialization of StreamingExecutor."""
        if self._streaming_executor is None:
            self._streaming_executor = StreamingExecutor(self.context, settings=self.settings)
            self._streaming_executor.on_finished = self._seal_async_stream
        return self._streaming_executor

    @property
    def hybrid_executor(self) -> HybridExecutor:
        """Lazy initialization of HybridExecutor."""
        if self._hybrid_executor is None:
            self._hybrid_executor = HybridExecutor(self.context, settings=self.settings)
            self._hybrid_executor.on_finished = self._on_hybrid_stream_finished
        return self._hybrid_executor

    def run_pipeline(
        self,
        pipeline_name: str,
        node_name: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        model_version: Optional[str] = None,
        hyperparams: Optional[Dict[str, Any]] = None,
        execution_mode: Optional[str] = "async",
        node_names: Optional[List[str]] = None,
    ) -> PipelineRunResult:
        """Execute one pipeline and return a typed description of what happened.

        ``node_names`` runs only those nodes of a batch pipeline, in dependency
        order among themselves; what they read from outside the set is read as
        it was last materialized — like a single node, but several.
        """
        # A long-lived process (the API) re-imports edited project code between
        # runs; fingerprints cached from an earlier run would certify the old
        # source. Each run hashes the code it actually executes.
        from ducta.core.code_fingerprint import clear_cache

        clear_cache()
        self._run_preflight(pipeline_name)

        pipeline = self.batch_executor.get_pipeline_config(pipeline_name)
        pipeline_type = pipeline.get("type", PipelineType.BATCH.value)

        if pipeline_type in [
            PipelineType.BATCH.value,
            PipelineType.ML.value,
            PipelineType.HYBRID.value,
        ]:
            requires_dates = pipeline.get("requires_dates", True)
            PipelineValidator.validate_required_params(
                pipeline_name,
                start_date,
                end_date,
                self.settings.start_date,
                self.settings.end_date,
                requires_dates=requires_dates,
            )

        if pipeline_type == PipelineType.STREAMING.value and execution_mode != "sync":
            import uuid
            from datetime import datetime, timezone

            # The run gets its id and ledger now; its certificate is sealed when the
            # stream ends (stopped, completed or failed) - see _seal_async_stream.
            run_id = uuid.uuid4().hex
            # Held until the stream ends: a second run of the same stream would share
            # its sinks (and checkpoints) while this one writes them.
            self._hold_stream_lock(
                run_id, self._acquire_run_lock(pipeline, pipeline_name, node_name, run_id)
            )
            try:
                RunLedger.start(self.context, run_id)
                self._async_stream_runs[run_id] = (pipeline_name, datetime.now(timezone.utc))
                execution_id = self.streaming_executor.execute(
                    pipeline_name, execution_mode, run_id=run_id
                )
            except BaseException:
                self._async_stream_runs.pop(run_id, None)
                self._release_stream_lock(run_id)
                raise
            return PipelineRunResult(
                pipeline=pipeline_name,
                run_id=run_id,
                status=RunStatus.RUNNING,
                streaming_execution_ids=[execution_id] if execution_id else [],
                certificate_error="sealed when the stream ends",
            )

        import uuid
        from datetime import datetime, timezone

        run_id = uuid.uuid4().hex
        # Before anything reads data: a run that cannot get its outputs to
        # itself must not start. Raises PipelineLockedError — nothing ran, so
        # no ledger and no certificate.
        run_lock = self._acquire_run_lock(pipeline, pipeline_name, node_name, run_id)
        try:
            ledger = RunLedger.start(self.context, run_id)
            started_at = datetime.now(timezone.utc)
            result = PipelineRunResult(pipeline=pipeline_name, run_id=run_id)
        except BaseException:
            # The lock is held until released: a failure before the run starts must not
            # leave these outputs locked for every later run of this process.
            run_lock.release()
            raise
        # A synchronous stream stopped by Ctrl+C or SIGTERM: sealed when it ends.
        stream_deferred = False
        try:
            if pipeline_type in (PipelineType.BATCH.value, PipelineType.ML.value):
                self.batch_executor.node_subset = list(node_names) if node_names else None
                try:
                    self.batch_executor.execute(
                        pipeline_name, node_name, start_date, end_date, model_version, hyperparams
                    )
                finally:
                    self.batch_executor.node_subset = None
                self._collect_batch_outcome(result)
            elif pipeline_type == PipelineType.HYBRID.value:
                if execution_mode != "sync":
                    # Registered before the streams start: one may end before this
                    # call returns (see _on_hybrid_stream_finished).
                    with self._hybrid_lock:
                        self._hybrid_runs[run_id] = {
                            "state": "running",
                            "event": None,
                            "pipeline": pipeline_name,
                            "started_at": started_at,
                            "run_window": self._effective_dates(start_date, end_date),
                        }
                hybrid_result = self.hybrid_executor.execute(
                    pipeline_name, start_date, end_date, model_version, hyperparams, execution_mode
                )
                self._collect_hybrid_outcome(result, hybrid_result)
            elif pipeline_type == PipelineType.STREAMING.value:
                execution_id = self.streaming_executor.execute(
                    pipeline_name, execution_mode, run_id=run_id
                )
                if execution_id:
                    result.streaming_execution_ids.append(execution_id)
            else:
                raise ValueError(f"Unsupported pipeline type: {pipeline_type}")
        except Exception as e:
            result.add_error(str(e))
            # The result — run id, certificate — is filled in by the `finally`
            # below and would be lost with the frame: the exception carries it,
            # so whoever reports the failure can say where its evidence is.
            try:
                e.run_result = result  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 — some exception types refuse attributes
                pass
            raise
        except BaseException as interrupt:
            # Ctrl+C, SystemExit (a SIGTERM handler): not an `Exception`, but the run did
            # not finish. Left alone the result keeps its initial SUCCESS, and the
            # certificate and the chain state below would say the pipeline completed.
            # A synchronous stream is the exception: stopping it is how it ends. Its
            # queries are still running here (the CLI stops them next), so its
            # certificate waits for the end, with its nodes, as an asynchronous one's
            # does; it was sealed here "failed", with no node.
            stream_deferred = (
                pipeline_type == PipelineType.STREAMING.value
                and self._defer_interrupted_stream(run_id, pipeline_name, started_at, run_lock)
            )
            if not stream_deferred:
                result.add_error(f"run interrupted ({type(interrupt).__name__})")
            raise
        finally:
            try:
                result.absorb_trace(ledger.node_details)
                result.resolve_status()
            except Exception as bookkeeping_exc:  # noqa: BLE001 — never mask the real error
                logger.debug("Could not fold the run trace into the result: {}", bookkeeping_exc)
            if run_lock.lost:
                ledger.note_gap(
                    "the run lock lease was lost during the run; another run may have "
                    "written the same outputs concurrently"
                )
            # A deferred run keeps its lock (the stream still writes its sinks): the
            # handover stores it with the run, released when the certificate is sealed.
            deferred, stream_event = self._hybrid_handover(run_id, result, run_lock)
            if deferred or stream_deferred:
                # The stream phase is still running: the certificate is sealed when
                # it ends, with its nodes (see _on_hybrid_stream_finished).
                result.certificate_error = "sealed when the stream ends"
            else:
                run_lock.release()
                status, error = result.status.value, result.primary_error
                if stream_event is not None and not _stream_succeeded(stream_event):
                    status, error = "failed", error or _stream_error(stream_event)
                cert_path, cert_error = self._emit_run_certificate(
                    pipeline_name=pipeline_name,
                    run_id=run_id,
                    started_at=started_at,
                    ended_at=datetime.now(timezone.utc),
                    status=status,
                    error=error,
                    mlops_run_id=result.mlops_run_id,
                    run_window=self._effective_dates(start_date, end_date),
                )
                result.certificate_path = cert_path
                result.certificate_error = cert_error
                if cert_error and self.settings.require_run_certificate and result.ok:
                    result.add_error(f"run certificate required but not written: {cert_error}")
            # Only a whole-pipeline run makes the pipeline "materialized".
            if result.ok and node_name is None and not node_names:
                self._record_chain_state(pipeline_name, pipeline_type, start_date, end_date)

        if result.failed:
            failure = PipelineExecutionError(
                pipeline=pipeline_name,
                message=(
                    f"Pipeline '{pipeline_name}' failed: "
                    f"{result.primary_error or 'no error detail'}"
                ),
                failed_nodes=[n.name for n in result.failed_nodes],
            )
            failure.run_result = result  # type: ignore[attr-defined]
            raise failure
        if node_name is None and not node_names:
            # Read before the training run starts: it resets the ledger.
            failed_checks = {
                check
                for entry in ledger.quality_results
                for check in entry.get("failed_checks") or []
            }
            result.retrain = self._maybe_retrain(
                pipeline_name, pipeline, run_id, failed_checks, hyperparams, start_date, end_date
            )
        # For the API, which reads what a run did off its context (like ``_run_id``).
        set_context_value(self.context, RETRAIN_ATTR, result.retrain)
        return result

    def _acquire_run_lock(
        self,
        pipeline: Dict[str, Any],
        pipeline_name: str,
        node_name: Optional[str],
        run_id: str,
    ) -> RunLock:
        """Lock every output this run will write (see ``ducta.core.run_lock``)."""
        s = self.settings
        lock = RunLock(
            RunLockSettings(
                enabled=s.run_lock_enabled,
                backend=s.run_lock_backend,
                ttl_seconds=s.run_lock_ttl_seconds,
                on_conflict=s.run_lock_on_conflict,
                wait_timeout_seconds=s.run_lock_wait_timeout_seconds,
                lock_dir=s.run_lock_dir,
            ),
            output_keys(self.context, pipeline, node_name),
            pipeline=pipeline_name,
            run_id=run_id,
        )
        lock.acquire()
        return lock

    def _collect_batch_outcome(self, result: PipelineRunResult) -> None:
        """Fold the batch executor's non-raising outcomes into the run result."""
        batch = self._batch_executor
        if batch is None:
            return
        node_executor = getattr(batch, "node_executor", None)
        gate_blocked = getattr(node_executor, "gate_blocked", None) or {}
        result.gate_blocked.update(gate_blocked)

        result.skipped.update(getattr(node_executor, "skipped", None) or {})

        skipped = getattr(batch, "_skipped_atomic_node", None)
        if skipped:
            result.skipped[skipped["node"]] = skipped["reason"]

        self._collect_mlops_outcome(result, batch)

    @staticmethod
    def _collect_mlops_outcome(result: PipelineRunResult, executor: Any) -> None:
        """Copy the tracked run's id and final metrics onto the result."""
        result.metrics.update(getattr(executor, "last_run_metrics", None) or {})
        mlops_run_id = getattr(executor, "last_mlops_run_id", None)
        if mlops_run_id:
            result.mlops_run_id = mlops_run_id

    def _collect_hybrid_outcome(self, result: PipelineRunResult, hybrid_result: Any) -> None:
        """Fold HybridExecutor's result dict into the typed run result."""
        hybrid = self._hybrid_executor
        node_executor = getattr(hybrid, "node_executor", None)
        result.gate_blocked.update(getattr(node_executor, "gate_blocked", None) or {})
        self._collect_mlops_outcome(result, hybrid)

        if not isinstance(hybrid_result, dict):
            return

        result.streaming_execution_ids.extend(hybrid_result.get("streaming_execution_ids") or [])
        for error in hybrid_result.get("errors") or []:
            result.errors.append(str(error))
        for node, info in (hybrid_result.get("batch_execution") or {}).items():
            if isinstance(info, dict) and info.get("status") == "skipped":
                result.skipped[node] = str(info.get("reason", "skipped"))
        if hybrid_result.get("status") == "failed":
            result.status = RunStatus.FAILED
            if not result.errors:
                result.errors.append("hybrid pipeline failed")

    def _hybrid_handover(
        self, run_id: str, result: PipelineRunResult, run_lock: Optional[RunLock] = None
    ) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """Whether an asynchronous hybrid run's certificate waits for its stream phase.

        It waits when the batch phase succeeded and a stream is still running. A stream
        that already ended hands back its event, and the certificate is sealed now; so is
        a run that failed (its streams were stopped) — a stream stopped that way must not
        seal a certificate saying "success".
        """
        if run_id not in (getattr(self, "_hybrid_runs", None) or {}):
            return False, None  # not an asynchronous hybrid run
        with self._hybrid_lock:
            entry = self._hybrid_runs.get(run_id)
            if entry is None:
                return False, None
            if result.ok and result.streaming_execution_ids and entry["event"] is None:
                entry["state"] = "deferred"
                entry["mlops_run_id"] = result.mlops_run_id
                # Stored under the same lock the finished event takes: it cannot be
                # sealed (and release it) before the lock is in place.
                entry["run_lock"] = run_lock
                return True, None
            self._hybrid_runs.pop(run_id, None)
            return False, entry["event"]

    def _on_hybrid_stream_finished(self, event: Dict[str, Any]) -> None:
        """A hybrid run's stream phase ended: seal its certificate, if it waits for it.

        Its stream nodes are already in the ledger (HybridExecutor records them first).
        Before run_pipeline has decided, the event is only kept for it.
        """
        from datetime import datetime, timezone

        run_id = str(event.get("run_id"))
        with self._hybrid_lock:
            entry = self._hybrid_runs.get(run_id)
            if entry is None:
                return
            if entry["state"] == "running":
                entry["event"] = event
                return
            self._hybrid_runs.pop(run_id, None)
        ok = _stream_succeeded(event)
        try:
            path, _error = self._emit_run_certificate(
                pipeline_name=entry["pipeline"],
                run_id=run_id,
                started_at=entry["started_at"],
                ended_at=datetime.now(timezone.utc),
                status=RunStatus.SUCCESS.value if ok else "failed",
                error=None if ok else _stream_error(event),
                mlops_run_id=entry.get("mlops_run_id"),
                run_window=entry.get("run_window"),
            )
        finally:
            if entry.get("run_lock") is not None:
                entry["run_lock"].release()
        if path:
            logger.info("Hybrid run {} ended; certificate: {}", run_id, path)

    def _defer_interrupted_stream(
        self, run_id: str, pipeline_name: str, started_at: Any, run_lock: RunLock
    ) -> bool:
        """Hand an interrupted synchronous stream run over to ``_seal_async_stream``.

        True when its certificate is (or already was) sealed by the stream's
        ``finished`` event: success for a clean stop, failed with the node that
        failed. False when no execution of the run is open (interrupted before it
        started): the caller seals it as an interrupted failure, as before.
        """
        executor = getattr(self, "_streaming_executor", None)
        manager = getattr(executor, "streaming_manager", None)
        is_live = getattr(manager, "is_run_live", None)
        if not callable(is_live):
            return False
        # Registered before looking: the event may come at any moment.
        self._async_stream_runs[run_id] = (pipeline_name, started_at)
        self._hold_stream_lock(run_id, run_lock)
        if is_live(run_id):
            return True
        if self._async_stream_runs.pop(run_id, None) is None:
            return True  # its finished event came meanwhile: sealed, lock released
        with self._hybrid_lock:
            self._stream_locks.pop(run_id, None)  # released by the caller instead
        return False

    def _hold_stream_lock(self, run_id: str, run_lock: RunLock) -> None:
        """Keep *run_lock* until the stream of *run_id* ends (see _release_stream_lock)."""
        with self._hybrid_lock:
            self._stream_locks[run_id] = run_lock

    def _release_stream_lock(self, run_id: str) -> None:
        locks = getattr(self, "_stream_locks", None)
        if not locks:
            return
        with self._hybrid_lock:
            run_lock = locks.pop(run_id, None)
        if run_lock is not None:
            run_lock.release()

    def open_stream_runs(self) -> List[str]:
        """Run ids whose certificate waits for a stream that has not ended."""
        with self._hybrid_lock:
            hybrid = [
                rid for rid, entry in self._hybrid_runs.items() if entry.get("state") == "deferred"
            ]
        return list(self._async_stream_runs) + hybrid

    def _seal_async_stream(self, event: Dict[str, Any]) -> None:
        """Seal the certificate of an asynchronous streaming run that just ended.

        The stream's nodes are already in the ledger (StreamingExecutor records them
        before calling this). A synchronous run is sealed by run_pipeline itself,
        unless it was interrupted while running (see _defer_interrupted_stream).
        """
        from datetime import datetime, timezone

        run_id = str(event.get("run_id"))
        run = self._async_stream_runs.pop(run_id, None)
        if run is None:
            return
        pipeline_name, started_at = run
        final = str(event.get("status") or "error")
        # "stopped" with a node that failed for good is not a success: Ctrl+C on a
        # pipeline one of whose nodes gave up used to seal "success".
        status = RunStatus.SUCCESS.value if _stream_succeeded(event) else "failed"
        try:
            path, error = self._emit_run_certificate(
                pipeline_name=pipeline_name,
                run_id=run_id,
                started_at=started_at,
                ended_at=datetime.now(timezone.utc),
                status=status,
                error=_stream_error(event),
            )
        finally:
            self._release_stream_lock(run_id)
        if path:
            logger.info(
                "Streaming run {} ended ({}); certificate: {}", event.get("run_id"), final, path
            )

    def _emit_run_certificate(
        self,
        *,
        pipeline_name: str,
        run_id: str,
        started_at: Any,
        ended_at: Any,
        status: str,
        error: Optional[str],
        mlops_run_id: Optional[str] = None,
        run_window: Optional[Tuple[Optional[str], Optional[str]]] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Assemble and persist the Run Certificate."""
        try:
            from ducta.core import certificate as cert_mod

            for problem in self.settings.evidence_problems:
                logger.error("Evidence policy: {}", problem)
            if not cert_mod.is_enabled(self.context):
                logger.warning(
                    "Run Certificate disabled by configuration (evidence_level=off); "
                    "run {} leaves no evidence behind.",
                    run_id,
                )
                return None, "disabled by configuration (evidence_level=off)"
            try:
                from ducta import __version__ as ducta_version
            except Exception:  # noqa: BLE001
                ducta_version = "unknown"

            env_name = self.settings.env or "base"

            cert = cert_mod.build_certificate(
                self.context,
                run_id=run_id,
                pipeline=pipeline_name,
                environment_name=str(env_name),
                status=status,
                started_at=started_at,
                ended_at=ended_at,
                ducta_version=ducta_version,
                error=error,
                mlops_run_id=mlops_run_id,
                run_window=run_window,
            )
            server_signs = cert_mod.signed_by_server()
            signing_key = None if server_signs else cert_mod.resolve_signing_key(self.context)
            if signing_key is not None:
                cert.sign(signing_key)
            elif server_signs:
                pass  # signed by the API server once this process ends (TO_SIGN_ATTR)
            elif self.settings.evidence_level == EVIDENCE_SIGNED:
                reason = "evidence_level is 'signed' but no signing key is configured"
                logger.error("Run Certificate NOT written for run {}: {}", run_id, reason)
                return None, reason
            run_dir = cert_mod.certificate_dir(self.context, run_id)
            path = cert_mod.write_certificate(cert, run_dir)
            if server_signs:
                pending = list(get_context_value(self.context, cert_mod.TO_SIGN_ATTR) or [])
                set_context_value(self.context, cert_mod.TO_SIGN_ATTR, [*pending, str(path)])
            logger.info("Run Certificate written: {} (run_id={}, status={})", path, run_id, status)
            # Step 3 of the README; the run id was only inside the line above.
            logger.info("  verify it: ducta certify verify --run-id {}", run_id)
            return str(path), None
        except Exception as e:  # noqa: BLE001 — a certificate must never break a run
            logger.opt(exception=True).error(
                "Run Certificate could NOT be written for run {} (pipeline '{}'): {}. "
                "This run has left no verifiable evidence. Set "
                "evidence_level: required to make this fail the run.",
                run_id,
                pipeline_name,
                e,
            )
            return None, f"certificate emission failed: {e}"

    def _run_preflight(self, pipeline_name: str) -> None:
        """Validate the pipeline's configuration before executing it."""
        if not self.settings.preflight_enabled:
            return
        try:
            from ducta.core.preflight import validate_pipeline

            report = validate_pipeline(self.context, pipeline_name)
        except Exception as e:  # noqa: BLE001 — never let a preflight bug block a valid run
            logger.warning(
                "Preflight validation itself raised an exception and was skipped "
                "for pipeline '{}' (continuing without preflight checks): {}",
                pipeline_name,
                e,
            )
            return

        for warn in report.warnings:
            logger.warning("Preflight: {}", warn)
        if not report.ok:
            raise PreflightError(pipeline_name, report.errors)

    def validate_pipeline(self, pipeline_name: str) -> bool:
        """Validate if a pipeline exists in the configuration."""
        return pipeline_name in self.context.pipelines

    def list_pipelines(self) -> List[str]:
        """List all available pipelines."""
        return list(self.context.pipelines.keys())

    def get_pipeline_info(self, pipeline_name: str) -> Dict[str, Any]:
        """Describe a pipeline for a human: its description and its node *names*."""
        if pipeline_name not in self.context.pipelines:
            return {
                "exists": False,
                "description": None,
                "nodes": [],
            }

        pipeline = self.context.pipelines[pipeline_name]
        if not isinstance(pipeline, dict):
            return {"exists": True, "description": None, "nodes": []}

        try:
            nodes = extract_pipeline_nodes(pipeline)
        except ValueError as e:  # a node entry no shape rule matches
            logger.warning(
                "Pipeline '{}' has a node entry that could not be named: {}", pipeline_name, e
            )
            nodes = []

        return {
            "exists": True,
            "description": pipeline.get("description", ""),
            "nodes": nodes,
        }

    def cancel_run(self) -> None:
        """Cancel the run in progress, from another thread (the API's cancel).

        Running nodes lose their Spark jobs and their writes, nodes not yet started do not
        start: nothing more lands, and the run's certificate says it did not succeed.
        :meth:`shutdown` alone only stops streams and releases pools.
        """
        from ducta.core.execution.cancellation import cancel_run

        cancel_run(self.context)

    def shutdown(self) -> None:
        """Unified shutdown with resource cleanup."""
        from concurrent.futures import ThreadPoolExecutor
        from concurrent.futures import TimeoutError as FutureTimeoutError

        shutdown_sequence = [
            (self._stop_streaming_queries, 5),
            (self._release_connection_pools, 10),
            (self._cleanup_memory, 20),
        ]

        for step, timeout in shutdown_sequence:
            ex = ThreadPoolExecutor(max_workers=1)
            try:
                logger.info("Executing shutdown step: {} (timeout={}s)", step.__name__, timeout)
                ex.submit(step).result(timeout=timeout)
            except FutureTimeoutError:
                logger.warning("Shutdown step {} timed out after {}s", step.__name__, timeout)
            except Exception as e:  # noqa: BLE001 — logged: the executor records the failure and goes on
                logger.error("Shutdown error in {}: {}", step.__name__, e)
            finally:
                ex.shutdown(wait=False)

    def _stop_streaming_queries(self) -> None:
        """Stop active streaming queries if the manager supports it"""

        for executor in (self._streaming_executor, self._hybrid_executor):
            if executor is None:
                continue
            try:
                executor.shutdown()
            except Exception:  # noqa: BLE001 — ignored: the executor records the failure and goes on
                pass

    def _release_connection_pools(self) -> None:
        """Release all database connections"""
        if hasattr(self.context, "connection_pools"):
            for pool in self.context.connection_pools.values():
                pool.shutdown()

    def _cleanup_memory(self) -> None:
        """Force memory cleanup"""
        gc.collect()
        if self.context.has_spark_session():
            try:
                self.context.spark.catalog.clearCache()
            except Exception:  # noqa: BLE001 — ignored: the executor records the failure and goes on
                pass
