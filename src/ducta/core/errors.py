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

import re
from typing import Any, Dict, List, Optional

JVM_GONE_PATTERN = re.compile(
    r"does not exist in the JVM"
    r"|Answer from Java side is empty"
    r"|Error while sending or receiving"
    r"|Java gateway process exited",
    re.IGNORECASE,
)

JVM_GONE_HINT = (
    "The Spark JVM stopped during this run, usually because it ran out of memory (look for "
    "java.lang.OutOfMemoryError above). Give it more with settings.spark_config: "
    "{spark.driver.memory: 4g}"
)


def is_jvm_gone(error: BaseException) -> bool:
    """Whether *error* is py4j reporting that the Spark JVM has gone away."""
    return bool(JVM_GONE_PATTERN.search(str(error)))


class DuctaError(Exception):
    """Base for every error ``ducta.core`` raises deliberately."""

    #: Default CLI exit code (see ``ducta.console.core.ExitCode``).
    exit_code: int = 1
    #: Whether retrying the identical operation could plausibly succeed.
    retryable: bool = False

    def __init__(
        self, message: str, *, cause: Optional[BaseException] = None, **context: Any
    ) -> None:
        super().__init__(message)
        self.message = message
        self.context: Dict[str, Any] = {k: v for k, v in context.items() if v is not None}
        if cause is not None:
            self.__cause__ = cause

    def to_dict(self) -> Dict[str, Any]:
        """Structured form, for API responses and structured logs."""
        return {
            "error": type(self).__name__,
            "message": self.message,
            "retryable": self.retryable,
            **self.context,
        }


class ConfigurationError(DuctaError):
    """The project's configuration is wrong. Nothing ran, and nothing will."""

    exit_code = 2  # ExitCode.CONFIGURATION_ERROR


class PipelineNotFoundError(ConfigurationError):
    """The requested pipeline does not exist in the configuration."""

    def __init__(self, pipeline: str, available: Optional[List[str]] = None) -> None:
        listing = ", ".join(sorted(available)) if available else "(none)"
        super().__init__(
            f"Pipeline '{pipeline}' not found. Available: {listing}",
            pipeline=pipeline,
            available=sorted(available) if available else [],
        )


class NodeNotFoundError(ConfigurationError):
    """A pipeline references a node that has no configuration."""

    def __init__(self, node: str, available: Optional[List[str]] = None) -> None:
        available = available or []
        shown = ", ".join(available[:10])
        if len(available) > 10:
            shown += f", ... (total: {len(available)} nodes)"
        super().__init__(
            f"Node '{node}' not found in configuration. Available nodes: {shown}",
            node=node,
        )


class DependencyCycleError(ConfigurationError):
    """A cycle in the node DAG or in inter-pipeline ``depends_on``."""

    def __init__(self, message: str, cycle: Optional[List[str]] = None) -> None:
        super().__init__(message, cycle=cycle)


class PreflightError(ConfigurationError):
    """Preflight validation rejected the pipeline before any node ran."""

    def __init__(self, pipeline: str, errors: List[str]) -> None:
        details = "\n  - ".join(errors)
        super().__init__(
            f"Preflight validation failed for pipeline '{pipeline}' "
            f"({len(errors)} error(s)):\n  - {details}\n"
            f"Fix the configuration or run `ducta config validate` for details. "
            f"Set global_config.preflight_enabled=false to bypass.",
            pipeline=pipeline,
            errors=errors,
        )


class ExecutionError(DuctaError):
    """A pipeline started but did not complete its work."""

    exit_code = 4  # ExitCode.EXECUTION_ERROR


class NodeExecutionError(ExecutionError):
    """A node failed."""

    def __init__(
        self,
        node: str,
        cause: Optional[BaseException] = None,
        phase: str = "execute",
        message: Optional[str] = None,
    ) -> None:
        detail = f"{type(cause).__name__}: {cause}" if cause else "unknown error"
        super().__init__(
            message or f"Node '{node}' failed during {phase} — {detail}",
            cause=cause,
            node=node,
            phase=phase,
            cause_type=type(cause).__name__ if cause else None,
        )
        self.node = node
        self.phase = phase
        self.cause = cause


class NodeTimeoutError(ExecutionError):
    """A node exceeded its configured timeout."""

    retryable = True

    def __init__(self, node: str, timeout_seconds: float) -> None:
        super().__init__(
            f"Node '{node}' exceeded its timeout ({timeout_seconds:.0f}s)",
            node=node,
            timeout_seconds=timeout_seconds,
        )
        self.node = node
        self.timeout_seconds = timeout_seconds


class NodeCancelledError(ExecutionError):
    """A node was cancelled (it exceeded its timeout or the run's, or the run was
    interrupted) and its remaining work — Spark jobs, dataset writes — was refused."""

    def __init__(self, node: str) -> None:
        super().__init__(
            f"Node '{node}' was cancelled (its time limit, or the run was interrupted); "
            "its remaining work was refused",
            node=node,
        )
        self.node = node


class PipelineLockedError(ExecutionError):
    """Another run holds the lock on one of this run's output datasets."""

    exit_code = 7  # ExitCode.LOCKED
    retryable = True

    def __init__(self, pipeline: str, key: str, holder: Optional[Dict[str, Any]] = None) -> None:
        held_by = ""
        if holder:
            held_by = (
                f" — held by run {holder.get('run_id', '?')} (pipeline "
                f"'{holder.get('pipeline', '?')}', host {holder.get('host', '?')}, "
                f"pid {holder.get('pid', '?')}, since {holder.get('acquired_at', '?')})"
            )
        super().__init__(
            f"Pipeline '{pipeline}' cannot start: output '{key}' is locked by another "
            f"run{held_by}",
            pipeline=pipeline,
            key=key,
            holder=holder,
        )
        self.pipeline = pipeline
        self.key = key
        self.holder = holder


class PipelineExecutionError(ExecutionError):
    """The pipeline as a whole failed, naming the node that caused it."""

    def __init__(
        self,
        pipeline: str,
        message: Optional[str] = None,
        failed_nodes: Optional[List[str]] = None,
        cause: Optional[BaseException] = None,
    ) -> None:
        super().__init__(
            message or f"Pipeline '{pipeline}' execution failed",
            cause=cause,
            pipeline=pipeline,
            failed_nodes=failed_nodes,
        )
        self.pipeline = pipeline
        self.failed_nodes = failed_nodes or []


class ChainStepNotRefreshedError(ExecutionError):
    """A chain step returned without refreshing its outputs."""


class ChainExecutionError(ExecutionError):
    """A pipeline chain stopped at one of its steps."""

    def __init__(
        self,
        failed_pipeline: str,
        step: int,
        total: int,
        cancelled: Optional[List[str]] = None,
        cause: Optional[BaseException] = None,
    ) -> None:
        message = f"Pipeline chain failed at '{failed_pipeline}' (step {step}/{total})."
        if cause is not None:
            message += f" {type(cause).__name__}: {cause}"
        if cancelled:
            message += f" Cancelled: {cancelled}."
        super().__init__(
            message,
            cause=cause,
            failed_pipeline=failed_pipeline,
            step=step,
            total=total,
            cancelled=cancelled,
        )
        self.failed_pipeline = failed_pipeline
        self.cancelled = cancelled or []


class MLOpsRequiredError(ExecutionError):
    """MLOps could not be initialized and ``mlops_required`` is set."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"MLOps initialization failed and is required by config "
            f"(mlops_required=true). Pipeline aborted. Error: {reason}",
            reason=reason,
        )


class DataError(DuctaError):
    """The pipeline ran but the data did not meet expectations."""

    exit_code = 4


class SchemaValidationError(DataError):
    """A node returned something that is not a usable DataFrame."""


class SanityCheckFailedError(DataError):
    """Preflight sanity checks failed with ``fail_fast``.

    Replaces a literal ``raise Exception(...)``, which could not be caught
    selectively by anything and read as an internal error to every caller.
    """

    def __init__(self, node: str, errors_count: int, detail: Optional[str] = None) -> None:
        super().__init__(
            f"Sanity checks failed for node '{node}': {errors_count} error(s)"
            + (f" — {detail}" if detail else ""),
            node=node,
            errors_count=errors_count,
        )
        self.node = node
        self.errors_count = errors_count


__all__ = [
    "ChainExecutionError",
    "ChainStepNotRefreshedError",
    "ConfigurationError",
    "DataError",
    "DependencyCycleError",
    "DuctaError",
    "ExecutionError",
    "MLOpsRequiredError",
    "NodeCancelledError",
    "NodeExecutionError",
    "NodeNotFoundError",
    "NodeTimeoutError",
    "PipelineExecutionError",
    "PipelineLockedError",
    "PipelineNotFoundError",
    "PreflightError",
    "SanityCheckFailedError",
    "SchemaValidationError",
]
