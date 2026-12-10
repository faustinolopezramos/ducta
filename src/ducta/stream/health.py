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

Health of streaming queries: whether each is active, failed or stalled, and one
readable line for a query's failure.
"""

import re
import time
from threading import Lock
from typing import Any, Dict, Optional, Tuple

from loguru import logger  # type: ignore

try:
    from pyspark.sql.streaming import StreamingQuery  # type: ignore
except ImportError:
    StreamingQuery = Any  # type: ignore

from ducta.stream.query_manager import (
    get_query_exception,
    is_query_active,
)

_PYTHON_ERROR_LINE = re.compile(r"^\s*([A-Za-z_][\w.]*(?:Error|Exception)): (.+)$")


def short_error(error: Any, limit: int = 500) -> str:
    """One readable line for a query's failure.

    Spark wraps an error raised in a Python UDF/transform in a JVM stack trace whose
    first thousand characters never reach the Python line that says what happened
    (``ValueError: poison record 5``); that line is kept next to the first one.
    """
    text = str(error or "")
    lines = [line for line in text.splitlines() if line.strip()]
    first = lines[0].strip() if lines else ""
    cause = None
    for line in reversed(lines):
        match = _PYTHON_ERROR_LINE.match(line)
        if match and not match.group(1).startswith(("org.", "java.", "scala.")):
            cause = f"{match.group(1)}: {match.group(2).strip()}"
            break
    if cause and cause not in first:
        first = f"{cause} ({first[: max(0, limit - len(cause) - 3)]})"
    return first[:limit]


#: Failures a restart cannot fix: the query replays the same batch from the same
#: checkpoint with the same code, and fails the same way. Matched in the text of the
#: query's exception (Spark carries the Python error's name in it). Not here:
#: DELTA_SCHEMA_CHANGED, which Delta asks to be solved by restarting the query.
_STATE_MARKERS = (
    "StateSchemaNotCompatible",
    "STATE_STORE_KEY_SCHEMA_NOT_COMPATIBLE",
    "STATE_STORE_VALUE_SCHEMA_NOT_COMPATIBLE",
    "schema for existing state",
)
_MERGE_DUPLICATES_MARKER = "appear more than once in the incoming batch"
NON_RETRYABLE_MARKERS = _STATE_MARKERS + (
    "WriteOperationError",
    "ConfigurationError",  # also StreamingConfigurationError
    "QualityConfigError",
    "QualityEngineError",
    "MALFORMED_RECORD_IN_PARSING",  # a Kafka source with on_malformed: fail
    "Malformed records are detected",
    "UNRESOLVED_COLUMN",
    "AnalysisException",
)


def is_retryable(error: Any) -> bool:
    """Whether restarting the query could make *error* go away."""
    text = str(error or "")
    return not any(marker in text for marker in NON_RETRYABLE_MARKERS)


def hint_for(error: Any, pipeline: str, node: str) -> Optional[str]:
    """What to do about a failure a restart cannot fix, when there is one thing to do."""
    text = str(error or "")
    if any(marker in text for marker in _STATE_MARKERS):
        return (
            "The node's logic no longer matches the state in its checkpoint; start it "
            f"from scratch with `ducta stream reset -p {pipeline} --node {node}`"
        )
    if "MALFORMED_RECORD_IN_PARSING" in text or "Malformed records are detected" in text:
        return (
            "A message does not match the source's json_schema (on_malformed: fail); "
            "fix the producer or the schema, or use on_malformed: quarantine"
        )
    if _MERGE_DUPLICATES_MARKER in text and "dedupe_order_by" not in text:
        return "Set merge.dedupe_order_by: <column> on the sink to keep the latest row per key"
    return None


class QueryHealthMonitor:
    """Monitor health of streaming queries."""

    def __init__(self, query: Any, query_name: str, timeout_seconds: float = 300):
        self.query = query
        self.query_name = query_name
        self.timeout_seconds = timeout_seconds
        # None until the first batch arrives; we don't start the stall-timer before that.
        self.last_progress_time: Optional[float] = None
        self.last_batch_id = None
        # ``timestamp`` of the last progress report seen. An idle query keeps its
        # batchId (no new batch runs) but Spark still reports progress every few
        # seconds, so a moving timestamp is proof of life that batchId alone is not.
        self.last_progress_stamp: Optional[str] = None
        self.error_message: Optional[str] = None
        self._lock = Lock()

    def _is_query_active(self) -> bool:
        return is_query_active(self.query)

    def _get_query_exception(self) -> Optional[Exception]:
        return get_query_exception(self.query)

    def _check_progress(self) -> bool:
        with self._lock:
            try:
                last_progress = getattr(self.query, "lastProgress", None)
                if not last_progress:
                    return True

                current_batch_id = last_progress.get("batchId")
                current_stamp = last_progress.get("timestamp")
                current_time = time.time()

                batch_advanced = (
                    current_batch_id is not None and current_batch_id != self.last_batch_id
                )
                stamp_advanced = (
                    current_stamp is not None and current_stamp != self.last_progress_stamp
                )
                if batch_advanced or stamp_advanced:
                    self.last_batch_id = current_batch_id
                    self.last_progress_stamp = current_stamp
                    self.last_progress_time = current_time
                    return True

                if self.last_progress_time is None:
                    self.last_progress_time = current_time
                    return True

                return (current_time - self.last_progress_time) <= self.timeout_seconds
            except (AttributeError, RuntimeError) as e:
                logger.debug(f"Query '{self.query_name}' progress check failed: {str(e)}")
                return False
            except Exception as e:  # noqa: BLE001 — logged: one query's failure must not stop the stream manager
                # Unexpected error - log but don't fail the health check
                logger.warning(
                    f"Unexpected error checking progress for '{self.query_name}': {str(e)}"
                )
                return True

    def _build_health_check_result(self) -> Tuple[bool, Optional[str]]:
        is_active = self._is_query_active()
        if not is_active:
            exception = self._get_query_exception()
            if exception:
                self.error_message = f"Query failed with exception: {str(exception)}"
                return False, self.error_message
            self.error_message = None
            return False, None

        if not self._check_progress():
            elapsed = time.time() - (self.last_progress_time or time.time())
            self.error_message = (
                f"Query stalled: no progress for {elapsed:.1f}s (timeout: {self.timeout_seconds}s)"
            )
            return False, self.error_message

        self.error_message = None
        return True, None

    def check_health(self) -> Tuple[bool, Optional[str]]:
        try:
            return self._build_health_check_result()
        except Exception as e:  # noqa: BLE001 — falls back: one query's failure must not stop the stream manager
            self.error_message = f"Error checking query health: {str(e)}"
            logger.error(f"Health check failed for '{self.query_name}': {self.error_message}")
            return False, self.error_message

    def get_status_dict(self) -> Dict[str, Any]:
        try:
            return {
                "query_name": self.query_name,
                "is_active": self._is_query_active(),
                "error": self.error_message,
                "last_batch_id": self.last_batch_id,
                "last_progress": getattr(self.query, "lastProgress", None),
            }
        except Exception:  # noqa: BLE001 — falls back: one query's failure must not stop the stream manager
            return {"query_name": self.query_name, "error": "Failed to get status"}
