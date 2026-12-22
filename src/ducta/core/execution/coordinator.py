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

DAG-aware parallel execution: submission, completion, cascades.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from concurrent.futures import as_completed as thread_as_completed
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from loguru import logger  # type: ignore

from ducta.core.errors import (
    JVM_GONE_HINT,
    NodeTimeoutError,
    PipelineExecutionError,
    is_jvm_gone,
)
from ducta.core.execution.cancellation import cancel_node
from ducta.core.execution.ml_builder import MLContextBuilder
from ducta.core.execution.output import report_node_failure
from ducta.core.execution.state import ThreadSafeExecutionState
from ducta.core.ledger import ledger_for
from ducta.core.settings import CoreSettings
from ducta.reporting import get_reporter


def node_timeout_for(node_config: Optional[Dict[str, Any]], default: int) -> int:
    """A node's time limit: its own ``timeout_seconds`` when it declares one, else *default*."""
    own = (node_config or {}).get("timeout")
    try:
        return int(own) if own else default
    except (TypeError, ValueError):
        return default


class ParallelCoordinator:
    """Coordinates parallel execution of nodes respecting DAG dependencies."""

    def __init__(
        self,
        context: Any,
        max_workers: int,
        node_timeout: int,
        is_ml_layer: bool,
        execute_callback: Callable,
        ml_builder: MLContextBuilder,
        settings: Optional[CoreSettings] = None,
    ) -> None:
        self.context = context
        self.settings = settings or CoreSettings.from_context(context)
        self._ledger = ledger_for(context)
        self.max_workers = max_workers
        self.node_timeout = node_timeout
        self.is_ml_layer = is_ml_layer
        self._execute_single_node = execute_callback
        self._ml_builder = ml_builder

    def coordinate(
        self,
        executor: ThreadPoolExecutor,
        execution_state: ThreadSafeExecutionState,
        dag: Dict[str, Set[str]],
        node_configs: Dict[str, Dict[str, Any]],
        start_date: Optional[str],
        end_date: Optional[str],
        ml_info: Dict[str, Any],
    ) -> None:
        """Coordinate the main execution loop until all nodes complete or failure occurs."""
        # `execution_timeout_seconds` used to be only a cap on the polling
        # interval: nothing stopped a run that exceeded it. Measured from here.
        self._run_started = time.time()
        while execution_state.has_work_pending():
            self._submit_ready_nodes(
                execution_state=execution_state,
                executor=executor,
                start_date=start_date,
                end_date=end_date,
                ml_info=ml_info,
                node_configs=node_configs,
            )

            if execution_state.get_running_count() > 0:
                self._process_completed_nodes(
                    execution_state=execution_state,
                    dag=dag,
                )

        if execution_state.get_running_count() > 0:
            logger.warning(
                "Pipeline ended with {} unfinished futures",
                execution_state.get_running_count(),
            )
            self._handle_unfinished_futures(execution_state)

    def cleanup(
        self,
        execution_state: ThreadSafeExecutionState,
        ml_info: Dict[str, Any],
    ) -> None:
        """Cleanup resources and handle final state after execution completes."""
        self._cleanup_futures(execution_state.get_running_items_snapshot())

        if execution_state.is_failed():
            # Which nodes did finish is part of what a failure means.
            self._print_summary(execution_state)
            raise self._build_failure_error(execution_state)

        unexecuted = execution_state.get_unaccounted_nodes()
        if unexecuted:
            raise RuntimeError(
                f"Pipeline ended with {len(unexecuted)} node(s) never executed: "
                f"{sorted(unexecuted)}. Check that their dependencies are part of "
                "this pipeline."
            )

        if self.is_ml_layer:
            self._log_ml_pipeline_summary(execution_state.execution_results, ml_info)

        self._print_summary(execution_state)

        logger.debug(
            f"Pipeline execution completed. Processed {execution_state.get_completed_count()} nodes."
        )

    def _print_summary(self, execution_state: ThreadSafeExecutionState) -> None:
        """The EXECUTION SUMMARY: one row per node with an outcome, counted in the banner.

        The banner counted completed nodes only ("1 node" for a three-node run whose gate
        blocked), and a skipped node had no row.
        """
        try:
            # The compact view prints its own summary: the reporter skips the banner.
            rows = self._summary_rows(execution_state)
            # A hybrid's batch phase says it is one: its stream nodes come after.
            scope = getattr(self.context, "_ducta_summary_scope", None)
            get_reporter().section(
                "summary",
                "EXECUTION SUMMARY",
                scope
                if isinstance(scope, str) and scope
                else f"{len(rows)} node{'' if len(rows) == 1 else 's'}",
            )
            get_reporter().run_summary(rows)
            registered = self._registered_models()
            if registered:
                get_reporter().models_registered(registered)
        except Exception:  # noqa: BLE001 — the summary is a courtesy: it never changes the outcome
            logger.debug("Could not print the execution summary", exc_info=True)

    def _registered_models(self) -> List[Dict[str, Any]]:
        """The model versions this run's training nodes registered, in node order."""
        found: List[Dict[str, Any]] = []
        for node in self._ledger.node_details:
            found += list(((node or {}).get("ml") or {}).get("registered") or [])
        return found

    def _summary_rows(
        self, execution_state: ThreadSafeExecutionState
    ) -> List[Tuple[str, str, float, List[Tuple[str, Optional[int]]]]]:
        """``(node, status, seconds, outputs)`` per node, in the order they started."""
        results = execution_state.get_execution_results_copy()
        rows = []
        for name, result in sorted(
            results.items(), key=lambda item: (item[1] or {}).get("start_time") or float("inf")
        ):
            result = result or {}
            start, end = result.get("start_time"), result.get("end_time")
            seconds = (end - start) if start and end else 0.0
            outputs = self._output_rows(result) if result.get("status") == "success" else []
            rows.append((name, str(result.get("status") or "unknown"), seconds, outputs))
        # Skipped nodes never ran, so they have no result: listed last.
        for name in sorted(execution_state.get_skipped_copy()):
            if name not in results:
                rows.append((name, "skipped", 0.0, []))
        return rows

    @staticmethod
    def _build_failure_error(execution_state: ThreadSafeExecutionState) -> PipelineExecutionError:
        """Build the pipeline-level error, chained to the node error that caused it."""
        first_failure = execution_state.get_first_failure()
        failed_nodes = sorted(
            name
            for name, result in execution_state.get_execution_results_copy().items()
            if isinstance(result, dict) and result.get("status") == "failed"
        )
        if not first_failure:
            return PipelineExecutionError(
                pipeline="", message="Pipeline execution failed due to node failures"
            )

        node_name, exception = first_failure
        detail = f"{type(exception).__name__}: {exception}" if exception else "unknown error"
        if exception and is_jvm_gone(exception):
            detail += f". {JVM_GONE_HINT}"
        others = [n for n in failed_nodes if n != node_name]
        suffix = f" (also failed: {others})" if others else ""

        return PipelineExecutionError(
            pipeline="",
            message=f"Pipeline execution failed: node '{node_name}' raised {detail}{suffix}",
            failed_nodes=failed_nodes,
            cause=exception,
        )

    def cancel_all(self, running_snapshot: List, hard: bool = False) -> None:
        """Cancel all running futures from a snapshot of (future, node_info) pairs.

        A future that already started cannot be cancelled. With *hard* (an interrupted
        run) each running node is also cancelled the way a timed-out one is: its writes
        are refused and its Spark jobs cancelled, so the process is not held up until
        the node finishes on its own.
        """
        if not running_snapshot:
            return
        logger.warning("Cancelling {} running futures", len(running_snapshot))
        for future, node_info in running_snapshot:
            node_name = node_info["node_name"]
            logger.warning("Cancelling future for node '{}'", node_name)
            try:
                future.cancel()
            except Exception:  # noqa: BLE001 — logged: one node's failure is recorded, the others go on
                logger.debug("Could not cancel future for node '{}'", node_name)
            if hard:
                try:
                    cancel_node(self.context, node_name)
                except Exception as e:  # noqa: BLE001 — stopping the others matters more
                    logger.debug("Could not hard-cancel node '{}': {}", node_name, e)
                # Recorded now: the node's own record comes when its thread ends,
                # after the certificate is sealed, and the node was missing from it.
                self._record_trace(
                    node_name,
                    "failed",
                    "run interrupted while the node was running",
                    duration=time.time() - node_info.get("start_time", time.time()),
                )
                self._ledger.note_gap(
                    f"node '{node_name}' was running when the run was interrupted; its "
                    "Spark jobs were cancelled and its writes refused, but work already "
                    "committed before the interrupt is not rolled back"
                )

    def _submit_ready_nodes(
        self,
        execution_state: ThreadSafeExecutionState,
        executor: ThreadPoolExecutor,
        start_date: Optional[str],
        end_date: Optional[str],
        ml_info: Dict[str, Any],
        node_configs: Dict[str, Dict[str, Any]],
    ) -> None:
        """Submit ready nodes for execution with enhanced context."""
        while execution_state.get_running_count() < self.max_workers:
            node_name = execution_state.pop_ready_node()
            if not node_name:
                break

            try:
                get_reporter().node_started(node_name)
            except Exception:  # noqa: BLE001 — logged: one node's failure is recorded, the others go on
                logger.info("Starting execution of node: {}", node_name)

            node_ml_info = self._ml_builder.prepare_node_ml_info(node_name, ml_info)

            future = executor.submit(
                self._execute_single_node, node_name, start_date, end_date, node_ml_info
            )
            execution_state.add_running_future(
                future,
                {
                    "node_name": node_name,
                    "start_time": time.time(),
                    "config": node_configs.get(node_name, {}),
                },
            )

    def _process_completed_nodes(
        self,
        execution_state: ThreadSafeExecutionState,
        dag: Dict[str, Set[str]],
    ) -> None:
        """Process completed nodes with timeout protection to prevent deadlock."""
        if execution_state.get_running_count() == 0:
            return

        future_list = execution_state.get_running_futures_snapshot()
        completed_futures = []
        max_timeout = self.settings.execution_timeout_seconds
        processing_timeout = min(30, max_timeout / 2)  # 30s or half of max

        # Never wait past the earliest running node's deadline. `_fail_timed_out_nodes`
        # only runs after this wait returns, so a flat 30s poll meant a
        # `node_timeout_seconds` below 30 was never enforced at all: the node ran
        # to completion and was recorded as a success, however far over budget.
        # Anything above 30s was already enforced (to within one poll) and is
        # unaffected.
        next_deadline = self._seconds_until_next_deadline(execution_state)
        if next_deadline is not None:
            processing_timeout = max(0.05, min(processing_timeout, next_deadline))

        try:
            for future in thread_as_completed(future_list, timeout=processing_timeout):
                completed_futures.append(future)
                node_info = execution_state.remove_running_future(future)
                if not node_info:
                    continue

                node_name = node_info["node_name"]
                should_break = self._handle_completed_future(
                    future, node_name, node_info, execution_state, dag
                )
                if should_break:
                    break

                if execution_state.has_ready_nodes():
                    break

        except TimeoutError:
            logger.warning(
                "Timeout ({:.1f}s) waiting for node completion. {} nodes still running.",
                processing_timeout,
                execution_state.get_running_count(),
            )
        except Exception as e:  # noqa: BLE001 — logged: one node's failure is recorded, the others go on
            logger.error("Unexpected error in _process_completed_nodes: {}", e)
            execution_state.set_failed()

        for future in completed_futures:
            if execution_state.check_running_future(future):
                execution_state.remove_running_future(future)

        self._fail_timed_out_nodes(execution_state)

        if execution_state.is_failed():
            self.cancel_all(execution_state.get_running_items_snapshot())

    def _seconds_until_next_deadline(
        self, execution_state: ThreadSafeExecutionState
    ) -> Optional[float]:
        """Time until the earliest-expiring running node hits ``node_timeout``.

        None when nothing is running. Zero (or negative, clamped by the caller)
        when a node is already over budget.
        """
        now = time.time()
        remaining = [
            self._timeout_for(info) - (now - info["start_time"])
            for _, info in execution_state.get_running_items_snapshot()
        ]
        if not remaining:
            return None
        run_started = getattr(self, "_run_started", None)
        if run_started is not None:
            remaining.append(self.settings.execution_timeout_seconds - (now - run_started))
        return float(min(remaining))

    def _timeout_for(self, node_info: Dict[str, Any]) -> int:
        """The node's own ``timeout`` when it declares one, else ``node_timeout_seconds``.

        `timeout` was a declared, validated node key that nothing read: a node
        configured with `timeout: 60` ran under the global limit, silently.
        """
        return node_timeout_for(node_info.get("config"), self.node_timeout)

    def _fail_timed_out_nodes(self, execution_state: ThreadSafeExecutionState) -> None:
        """Mark any running node that exceeded its timeout as failed."""
        now = time.time()
        for future, node_info in execution_state.get_running_items_snapshot():
            # A finished future can still sit in `running`: `_process_completed_nodes`
            # breaks out of its `as_completed` loop as soon as new nodes become
            # ready, deferring the rest to the next pass. Judging those by elapsed
            # time alone reported a node that had completed inside its budget as a
            # timeout. The next pass reads its real result.
            if future.done():
                continue

            elapsed = now - node_info["start_time"]
            limit = self._timeout_for(node_info)
            if elapsed <= limit:
                continue

            node_name = node_info["node_name"]
            logger.error(
                "Node '{}' exceeded node timeout ({:.0f}s > {}s) — aborting pipeline. "
                "The underlying thread cannot be killed and may keep running until "
                "the process exits.",
                node_name,
                elapsed,
                limit,
            )
            timeout_error = NodeTimeoutError(node_name, limit)
            execution_state.mark_failed(
                node_name,
                {
                    "status": "failed",
                    "error": f"Node execution timeout exceeded ({limit}s)",
                    "error_type": "TimeoutError",
                    "start_time": node_info["start_time"],
                    "end_time": now,
                    "config": node_info.get("config", {}),
                },
                exception=timeout_error,
            )
            execution_state.remove_running_future(future)
            self._record_trace(
                node_name,
                "failed",
                f"Node execution timeout exceeded ({limit}s)",
                duration=elapsed,
            )
            self._cancel_timed_out(node_name, f"exceeded its timeout of {limit}s")
            try:
                future.cancel()
            except Exception:  # noqa: BLE001 — logged: one node's failure is recorded, the others go on
                logger.debug("Could not cancel timed-out future for node '{}'", node_name)

        self._fail_on_execution_timeout(execution_state)

    def _cancel_timed_out(self, node_name: str, why: str) -> None:
        """Stop what can be stopped of a timed-out node, and say what could not.

        Its Spark jobs are cancelled on the cluster and its writes refused
        (see ``ducta.core.execution.cancellation``). Pure-Python work in the
        thread may still run to completion, but it can no longer land output.
        """
        cancel_node(self.context, node_name)
        self._ledger.note_gap(
            f"node '{node_name}' {why}; its Spark jobs were cancelled and its writes "
            "refused, but work already committed before the timeout is not rolled back"
        )

    def _fail_on_execution_timeout(self, execution_state: ThreadSafeExecutionState) -> None:
        """Fail the run, and cancel every running node, past ``execution_timeout_seconds``."""
        run_started = getattr(self, "_run_started", None)
        if run_started is None:
            return
        limit = self.settings.execution_timeout_seconds
        elapsed = time.time() - run_started
        if elapsed <= limit:
            return
        running = execution_state.get_running_items_snapshot()
        logger.error(
            "Pipeline exceeded execution_timeout_seconds ({:.0f}s > {}s) — cancelling {} "
            "running node(s)",
            elapsed,
            limit,
            len(running),
        )
        for future, node_info in running:
            node_name = node_info["node_name"]
            execution_state.mark_failed(
                node_name,
                {
                    "status": "failed",
                    "error": f"Pipeline execution timeout exceeded ({limit}s)",
                    "error_type": "TimeoutError",
                    "start_time": node_info["start_time"],
                    "end_time": time.time(),
                    "config": node_info.get("config", {}),
                },
                exception=NodeTimeoutError(node_name, limit),
            )
            execution_state.remove_running_future(future)
            self._record_trace(
                node_name,
                "failed",
                f"Pipeline execution timeout exceeded ({limit}s)",
                duration=time.time() - node_info["start_time"],
            )
            self._cancel_timed_out(node_name, f"was running when the pipeline exceeded {limit}s")
        execution_state.set_failed()

    def _handle_completed_future(
        self,
        future,
        node_name: str,
        node_info: Dict[str, Any],
        execution_state: ThreadSafeExecutionState,
        dag: Dict[str, Set[str]],
    ) -> bool:
        """Handle a single completed future. Returns True if execution should break."""
        from ducta.check.core import QualityGateBlocked
        from ducta.gate.exceptions import MissingDependencyError

        try:
            future.result(timeout=5)
            self._handle_node_success(node_name, node_info, execution_state, dag)
            return False

        except TimeoutError as te:
            if future.done():
                self._handle_node_failure(node_name, node_info, execution_state, te)
            else:
                self._handle_node_timeout(node_name, node_info, execution_state, te)
            return True

        except QualityGateBlocked as gb:
            return self._handle_gate_block(node_name, node_info, execution_state, dag, gb)

        except MissingDependencyError as mde:
            return self._handle_missing_deps_skip(node_name, execution_state, dag, mde)

        except Exception as e:  # noqa: BLE001 — one node's failure is recorded, the others go on
            self._handle_node_failure(node_name, node_info, execution_state, e)
            return True

    def _handle_gate_block(
        self,
        node_name: str,
        node_info: Dict[str, Any],
        execution_state: ThreadSafeExecutionState,
        dag: Dict[str, Set[str]],
        gate_blocked: Exception,
    ) -> bool:
        """Apply a blocking quality gate's behavior. Returns True to abort the run."""
        gate_result = getattr(gate_blocked, "gate_result", None)
        behavior = (
            getattr(getattr(gate_result, "behavior", None), "value", None) or "skip_downstream"
        )

        if behavior == "stop_all":
            self._handle_node_failure(node_name, node_info, execution_state, gate_blocked)
            return True

        info = {
            "status": "gate_blocked",
            "error": str(gate_blocked),
            "start_time": node_info.get("start_time"),
            "end_time": time.time(),
            "config": node_info.get("config", {}),
        }
        execution_state.mark_gate_blocked(node_name, info)
        self._cascade_skip(
            node_name,
            dag,
            execution_state,
            reason_fn=lambda dep: f"skipped: upstream quality gate blocked at '{node_name}'",
            log_message=(
                "Quality gate blocked node '{}' (behavior=skip_downstream); skipping {} "
                "descendant(s): {}"
            ),
        )
        return False

    def _handle_missing_deps_skip(
        self,
        node_name: str,
        execution_state: ThreadSafeExecutionState,
        dag: Dict[str, Set[str]],
        missing_deps: Exception,
    ) -> bool:
        """Skip a node whose declared inputs aren't available yet (e.g. an
        upstream dependency hasn't run), and cascade the skip to its
        transitive descendants — same mechanism as a blocked quality gate,
        different trigger. Never a failure; returns False (doesn't abort the
        run).
        """
        reason = f"skipped: missing inputs — {missing_deps}"
        execution_state.mark_skipped(node_name, reason)
        # No _record_trace for node_name itself: execute_single_node already
        # recorded it as "skipped" on its way out. Recording it again put two
        # entries for one node in the run certificate — and the other said
        # "failed". Same division of labour as _handle_gate_block: the node's
        # own trace belongs to the runner, the cascade below belongs here.

        self._cascade_skip(
            node_name,
            dag,
            execution_state,
            reason_fn=lambda dep: (
                f"skipped: missing inputs — upstream node '{node_name}' skipped"
            ),
            log_message="Node '{}' skipped (missing inputs); skipping {} descendant(s): {}",
        )
        return False

    def _cascade_skip(
        self,
        node_name: str,
        dag: Dict[str, Set[str]],
        execution_state: ThreadSafeExecutionState,
        reason_fn: Callable[[str], str],
        log_message: str,
    ) -> Set[str]:
        """Mark every transitive descendant of ``node_name`` as skipped and
        record its trace, then log a summary.

        Shared by ``_handle_gate_block`` and ``_handle_missing_deps_skip``,
        which previously each carried an identical copy of this loop —
        differing only in the per-descendant skip reason and the log message.
        """
        descendants = self._transitive_descendants(node_name, dag)
        for dep in descendants:
            reason = reason_fn(dep)
            execution_state.mark_skipped(dep, reason)
            self._record_trace(dep, "skipped", reason)

        logger.warning(log_message, node_name, len(descendants), sorted(descendants))
        return descendants

    def _record_trace(
        self, node_name: str, status: str, error: Optional[str], duration: float = 0.0
    ) -> None:
        """Append a node outcome to ``context._run_node_details`` (for the certificate).

        Runs in the single coordinate loop; ``list.append`` is atomic under the GIL.
        """
        node_config = (getattr(self.context, "nodes_config", {}) or {}).get(node_name, {}) or {}
        raw_out = node_config.get("output", [])
        outputs = list(raw_out.values()) if isinstance(raw_out, dict) else list(raw_out or [])
        self._ledger.record_node(
            name=node_name,
            status=status,
            duration_seconds=max(0.0, duration),
            outputs=outputs,
            error=error,
            node_type=node_config.get("type", "batch"),
        )

    @staticmethod
    def _transitive_descendants(node_name: str, dag: Dict[str, Set[str]]) -> Set[str]:
        """All nodes reachable from ``node_name`` via the dependents adjacency ``dag``."""
        seen: Set[str] = set()
        stack = list(dag.get(node_name, set()))
        while stack:
            nxt = stack.pop()
            if nxt in seen:
                continue
            seen.add(nxt)
            stack.extend(dag.get(nxt, set()))
        return seen

    def _handle_node_success(
        self,
        node_name: str,
        node_info: Dict[str, Any],
        execution_state: ThreadSafeExecutionState,
        dag: Dict[str, Set[str]],
    ) -> None:
        """Handle successful node completion."""
        result_dict = {
            "status": "success",
            "start_time": node_info["start_time"],
            "end_time": time.time(),
            "config": node_info["config"],
        }
        execution_state.mark_completed(node_name, result_dict)
        self._maybe_pause(node_name)

        try:
            duration = time.time() - node_info["start_time"]
            get_reporter().node_completed(node_name, duration, self._output_rows(node_info))
        except Exception:  # noqa: BLE001 — logged: one node's failure is recorded, the others go on
            logger.info("Node '{}' completed successfully", node_name)

        newly_ready = self._find_newly_ready_nodes(node_name, dag, execution_state)
        execution_state.add_to_ready_queue(newly_ready)

    def _output_rows(self, node_info: Dict[str, Any]) -> List[Tuple[str, Optional[int]]]:
        """``(dataset, rows)`` for each output the node wrote, from its fingerprints."""
        config = node_info.get("config") or {}
        outputs = config.get("outputs") or config.get("output") or []
        if isinstance(outputs, str):
            outputs = [outputs]
        fingerprints = getattr(self.context, "_output_fingerprints", None) or {}
        rows: List[Tuple[str, Optional[int]]] = []
        for key in outputs if isinstance(outputs, (list, tuple)) else []:
            fp = fingerprints.get(key) if isinstance(fingerprints, dict) else None
            count = fp.get("row_count") if isinstance(fp, dict) else None
            rows.append((str(key), int(count) if isinstance(count, int) else None))
        return rows

    def _maybe_pause(self, node_name: str) -> None:
        """A data breakpoint: after *node_name*, wait (nothing new starts) until resumed.

        The pause does not count towards the run's execution timeout.
        """
        breakpoints = getattr(self.context, "pause_after", None) or ()
        hook = getattr(self.context, "breakpoint_hook", None)
        if node_name not in breakpoints or hook is None:
            return
        paused = time.time()
        try:
            hook(node_name)
        finally:
            if hasattr(self, "_run_started"):
                self._run_started += time.time() - paused

    def _handle_node_timeout(
        self,
        node_name: str,
        node_info: Dict[str, Any],
        execution_state: ThreadSafeExecutionState,
        timeout_error: BaseException,
    ) -> None:
        """Handle node timeout failure."""
        error_info = {
            "status": "failed",
            "error": "Node execution timeout exceeded",
            "error_type": "TimeoutError",
            "start_time": node_info["start_time"],
            "end_time": time.time(),
            "config": node_info["config"],
        }
        execution_state.mark_failed(node_name, error_info, exception=timeout_error)
        logger.error("Node '{}' exceeded timeout: {}", node_name, timeout_error)

    def _handle_node_failure(
        self,
        node_name: str,
        node_info: Dict[str, Any],
        execution_state: ThreadSafeExecutionState,
        error: Exception,
    ) -> None:
        """Handle node execution failure with elegant error reporting."""
        error_info = {
            "status": "failed",
            "error": str(error),
            "error_type": type(error).__name__,
            "start_time": node_info["start_time"],
            "end_time": time.time(),
            "config": node_info.get("config", {}),
        }
        execution_state.mark_failed(node_name, error_info, exception=error)

        report_node_failure(error, node_name)

    def _find_newly_ready_nodes(
        self,
        completed_node: str,
        dag: Dict[str, Set[str]],
        execution_state: ThreadSafeExecutionState,
    ) -> List[str]:
        """Find nodes that became ready after completing a node."""
        newly_ready = []
        running_nodes = execution_state.get_running_node_names()
        queued_nodes = execution_state.get_queued_node_names()

        for dependent in dag.get(completed_node, set()):
            if (
                execution_state.is_completed(dependent)
                or dependent in running_nodes
                or dependent in queued_nodes
            ):
                continue

            dependencies = execution_state.node_deps.get(dependent, [])

            if all(execution_state.is_completed(dep) for dep in dependencies):
                newly_ready.append(dependent)

        return newly_ready

    def _handle_unfinished_futures(self, execution_state: ThreadSafeExecutionState) -> None:
        """Handle any unfinished futures at the end of execution."""
        snapshot = execution_state.get_running_items_snapshot()
        if not snapshot:
            return

        logger.warning("Handling {} unfinished futures", len(snapshot))

        future_to_info = {future: info for future, info in snapshot}
        futures = list(future_to_info)

        try:
            for future in thread_as_completed(futures, timeout=5):
                node_info = future_to_info[future]
                node_name = node_info["node_name"]
                try:
                    future.result()
                    logger.info("Late completion of node '{}'", node_name)
                except Exception as e:  # noqa: BLE001 — logged: one node's failure is recorded, the others go on
                    logger.error("Late failure of node '{}': {}", node_name, e)
                execution_state.remove_running_future(future)
        except TimeoutError:
            logger.warning("Grace period (5s) expired; cancelling remaining futures")

        for future in futures:
            if not future.done():
                node_info = future_to_info.get(future)
                node_name = node_info["node_name"] if node_info else "<unknown>"
                logger.warning("Cancelling unfinished future for node '{}'", node_name)
                # `cancel()` is a no-op on a future that already started, and a
                # thread cannot be killed: this node keeps running — still
                # writing datasets and still appending to the ledger's
                # fingerprint dicts — after the certificate for this run has
                # been sealed. That makes the certificate's account of the run
                # incomplete by construction, so it has to say so instead of
                # being sealed as if the node had never existed.
                self._ledger.note_gap(
                    f"node '{node_name}' was still running when the run ended; its "
                    "outputs and fingerprints may be missing from this certificate, "
                    "and it may have kept writing after the certificate was sealed"
                )
                try:
                    future.cancel()
                except Exception:  # noqa: BLE001 — ignored: one node's failure is recorded, the others go on
                    pass

    def _cleanup_futures(self, running_snapshot: List) -> None:
        """Ensure all futures are properly cleaned up from a snapshot."""
        if not running_snapshot:
            return

        logger.debug("Cleaning up {} remaining futures", len(running_snapshot))

        for future, node_info in running_snapshot:
            node_name = node_info["node_name"]
            try:
                if not future.done():
                    future.cancel()
                else:
                    try:
                        future.result(timeout=0.1)
                    except Exception:  # noqa: BLE001 — ignored: one node's failure is recorded, the others go on
                        pass
            except Exception as e:  # noqa: BLE001 — logged: one node's failure is recorded, the others go on
                logger.debug("Error during cleanup of future for '{}': {}", node_name, e)

    def _log_ml_pipeline_summary(
        self, execution_results: Dict[str, Any], ml_info: Dict[str, Any]
    ) -> None:
        """Log comprehensive ML pipeline execution summary."""
        successful_nodes = [
            name for name, result in execution_results.items() if result.get("status") == "success"
        ]
        failed_nodes = [
            name for name, result in execution_results.items() if result.get("status") == "failed"
        ]
        total_time = sum(
            r.get("end_time", 0) - r.get("start_time", 0) for r in execution_results.values()
        )

        logger.info(
            "ML pipeline summary — success: {}, failed: {}, project: {}, time: {:.2f}s",
            len(successful_nodes),
            len(failed_nodes),
            ml_info.get("project_name", "Unknown"),
            total_time,
        )
        if successful_nodes:
            logger.info("Successful nodes: {}", ", ".join(successful_nodes))
        if failed_nodes:
            # node_error: the CLI's compact view has already shown each failure.
            logger.bind(node_error=True).error("Failed nodes: {}", ", ".join(failed_nodes))

        try:
            get_reporter().section(
                "summary",
                "ML PIPELINE SUMMARY",
                f"{len(successful_nodes)}/{len(successful_nodes) + len(failed_nodes)} nodes",
            )
        except Exception:  # noqa: BLE001 — ignored: one node's failure is recorded, the others go on
            pass
