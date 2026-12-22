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

import time
from collections import deque
from threading import Lock
from typing import Any, Callable, Deque, Dict, Iterable, Optional

from loguru import logger  # type: ignore

try:
    from pyspark.sql.streaming import StreamingQueryListener  # type: ignore

    _LISTENER_AVAILABLE = True
except ImportError:  # PySpark not installed or too old to expose the listener API
    StreamingQueryListener = object  # type: ignore
    _LISTENER_AVAILABLE = False


def listener_available() -> bool:
    """Return True when the PySpark StreamingQueryListener API is importable."""
    return _LISTENER_AVAILABLE


class StreamingProgressSink:
    """Thread-safe store for per-query streaming progress (push model).

    Fed by :class:`DuctaProgressListener` from Spark's own
    ``onQueryProgress`` callbacks, so reading status costs no py4j RPC and no
    extra micro-batch work. Keyed by query *name* (Ducta sets a deterministic
    ``queryName`` per node) with the query id tracked for cross-reference.
    """

    def __init__(self, max_history: int = 50) -> None:
        self._lock = Lock()
        self._max_history = max(1, int(max_history))
        # query_name -> latest progress summary dict
        self._latest: Dict[str, Dict[str, Any]] = {}
        # query_name -> rolling window of triggerExecution durations (ms)
        self._trigger_ms: Dict[str, Deque[float]] = {}
        # query_id -> query_name
        self._id_to_name: Dict[str, str] = {}
        # query_name -> stable history key. A query's name carries its execution
        # id, so it differs on every run; durations are therefore windowed under
        # a key that identifies the *node* (pipeline + node) and survives runs.
        self._history_key: Dict[str, str] = {}
        # query_name -> when a report last showed input rows (or the first report)
        self._last_data: Dict[str, float] = {}
        # query_name -> running totals: input rows seen, batches that had any, and the
        # last batch id counted (idle reports repeat a batch id and must not recount it)
        self._totals: Dict[str, Dict[str, Any]] = {}
        # Queries already forgotten: a report Spark delivers after that (its listener
        # bus is asynchronous) must not start a second count of the same batches.
        self._closed: Deque[str] = deque(maxlen=1000)
        #: Called as ``(query_name, summary)`` for each report of a new batch with
        #: input rows (the stream journal); outside the lock, errors ignored.
        self.listener: Optional[Callable[[str, Dict[str, Any]], None]] = None

    @staticmethod
    def _duration(progress: Any, key: str) -> Optional[float]:
        """Pull a numeric duration (ms) from a progress object's durationMs map."""
        try:
            duration_map = getattr(progress, "durationMs", None)
            if duration_map is None and isinstance(progress, dict):
                duration_map = progress.get("durationMs")
            if not duration_map:
                return None
            # durationMs may be a Java map proxy; .get works on both dict and proxy.
            value = duration_map.get(key)
            return float(value) if value is not None else None
        except Exception:  # noqa: BLE001 — falls back: a Spark listener must never break the stream
            return None

    @staticmethod
    def _attr(progress: Any, name: str) -> Any:
        if isinstance(progress, dict):
            return progress.get(name)
        return getattr(progress, name, None)

    @classmethod
    def _state_metrics(cls, progress: Any) -> Dict[str, Any]:
        """What a stateful query (aggregation, join, dedupe) and its sources report.

        Event time and watermark, rows/memory held in state, rows dropped as late,
        how far the query is behind its sources, and what it reads. Every value is
        None when Spark does not report it (a stateless query, an older Spark).
        """
        out: Dict[str, Any] = {
            "watermark": None,
            "eventTimeMax": None,
            "stateRows": None,
            "stateMemoryBytes": None,
            "lateRowsDropped": None,
            "sourceLag": None,
            "sources": None,
        }
        try:
            event_time = cls._attr(progress, "eventTime") or {}
            if hasattr(event_time, "get"):
                out["watermark"] = event_time.get("watermark")
                out["eventTimeMax"] = event_time.get("max")
        except Exception:  # noqa: BLE001 — ignored: a Spark listener must never break the stream
            pass
        try:
            operators = list(cls._attr(progress, "stateOperators") or [])
            if operators:
                out["stateRows"] = sum(int(cls._attr(o, "numRowsTotal") or 0) for o in operators)
                out["stateMemoryBytes"] = sum(
                    int(cls._attr(o, "memoryUsedBytes") or 0) for o in operators
                )
                out["lateRowsDropped"] = sum(
                    int(cls._attr(o, "numRowsDroppedByWatermark") or 0) for o in operators
                )
        except Exception:  # noqa: BLE001 — ignored: a Spark listener must never break the stream
            pass
        try:
            sources = list(cls._attr(progress, "sources") or [])
            if sources:
                out["sources"] = [str(cls._attr(s, "description") or "?") for s in sources]
                lags = []
                for source in sources:
                    metrics = cls._attr(source, "metrics") or {}
                    for key in ("maxOffsetsBehindLatest", "numFilesOutstanding"):
                        value = metrics.get(key) if hasattr(metrics, "get") else None
                        if value is None or value == "":
                            continue
                        try:
                            lags.append(float(value))
                        except (TypeError, ValueError):
                            pass
                out["sourceLag"] = max(lags) if lags else None
        except Exception:  # noqa: BLE001 — ignored: a Spark listener must never break the stream
            pass
        return out

    def register_history_key(self, query_name: str, history_key: str) -> None:
        """Window *query_name*'s batch durations under *history_key*.

        Lets the adaptive trigger find what earlier runs of the same node
        measured, even though each run's query has a different name. The
        history lives in this process only.
        """
        with self._lock:
            self._history_key[query_name] = history_key

    def record(self, progress: Any) -> None:
        """Record a single StreamingQueryProgress event."""
        try:
            query_name = self._attr(progress, "name")
            if not query_name:
                # Unnamed queries can't be correlated to a node; skip quietly.
                return
            if query_name in self._closed:
                return
            query_id = self._attr(progress, "id")
            trigger_ms = self._duration(progress, "triggerExecution")

            summary = {
                "batchId": self._attr(progress, "batchId"),
                "numInputRows": self._attr(progress, "numInputRows"),
                "inputRowsPerSecond": self._attr(progress, "inputRowsPerSecond"),
                "processedRowsPerSecond": self._attr(progress, "processedRowsPerSecond"),
                "triggerExecutionMs": trigger_ms,
                "addBatchMs": self._duration(progress, "addBatch"),
                "getBatchMs": self._duration(progress, "getBatch"),
                "queryPlanningMs": self._duration(progress, "queryPlanning"),
                "walCommitMs": self._duration(progress, "walCommit"),
                **self._state_metrics(progress),
            }

            now = time.time()
            rows = summary["numInputRows"]
            new_batch = False
            with self._lock:
                if (
                    isinstance(rows, (int, float)) and rows > 0
                ) or query_name not in self._last_data:
                    self._last_data[query_name] = now
                totals = self._totals.setdefault(
                    query_name, {"rows": 0.0, "batches": 0, "last_batch": None, "seen": set()}
                )
                # Every batch id counted, not only the last: reconcile() replays the
                # query's recent reports, most of which were counted already.
                if (
                    isinstance(rows, (int, float))
                    and rows > 0
                    and summary["batchId"] not in totals["seen"]
                ):
                    totals["rows"] += rows
                    totals["batches"] += 1
                    totals["last_batch"] = summary["batchId"]
                    totals["seen"].add(summary["batchId"])
                    new_batch = True
                self._latest[query_name] = summary
                if query_id is not None:
                    self._id_to_name[str(query_id)] = query_name
                # An idle report (no input rows) times a trigger that did no work: a
                # few ms that, averaged in, would pull the adaptive interval far
                # below what a real batch takes. Only batches with data count.
                idle_report = isinstance(rows, (int, float)) and rows <= 0
                if trigger_ms is not None and not idle_report:
                    window = self._trigger_ms.setdefault(
                        self._history_key.get(query_name, query_name),
                        deque(maxlen=self._max_history),
                    )
                    window.append(trigger_ms)
            listener = self.listener
            if new_batch and listener is not None:
                listener(query_name, dict(summary))
        except Exception as e:  # never let a metrics callback break the stream  # noqa: BLE001 — logged: a Spark listener must never break the stream
            logger.debug(f"StreamingProgressSink.record ignored an event: {e}")

    def seed(self, history_key: str, trigger_ms: Iterable[float]) -> None:
        """Start *history_key*'s window with durations an earlier run measured (the
        stream journal), unless this process already has its own."""
        values = [float(v) for v in trigger_ms if isinstance(v, (int, float)) and v > 0]
        if not values:
            return
        with self._lock:
            if self._trigger_ms.get(history_key):
                return
            self._trigger_ms[history_key] = deque(
                values[-self._max_history :], maxlen=self._max_history
            )

    def get_latest(self, query_name: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            value = self._latest.get(query_name)
            if value is None:
                return None
            result = dict(value)
            # How long the query has been reporting without input rows: an idle
            # source, which is healthy, as opposed to a stall, which is not.
            last_data = self._last_data.get(query_name)
            result["idleSeconds"] = 0.0 if last_data is None else max(0.0, time.time() - last_data)
            return result

    def totals(self, query_name: str) -> Optional[Dict[str, float]]:
        """Input rows and batches (with data) this query has processed so far."""
        with self._lock:
            value = self._totals.get(query_name)
            if value is None:
                return None
            return {"rows": value["rows"], "batches": value["batches"]}

    def avg_trigger_ms(self, query_name: str) -> Optional[float]:
        """Mean triggerExecution (ms) over the rolling window, or None if no data.

        *query_name* is a query name, or the history key it was registered under.
        """
        with self._lock:
            window = self._trigger_ms.get(query_name)
            if not window:
                return None
            return sum(window) / len(window)

    def reconcile(self, query_name: str, progresses: Iterable[Any]) -> None:
        """Count the batches of *progresses* (a query's ``recentProgress``) not seen yet.

        Spark delivers progress events to listeners asynchronously: a short query
        (``available_now``) can end before its last events arrive, and the closing
        summary reported 1 batch and 3 rows of a run that wrote 5 batches and 15
        rows. ``recentProgress`` is the driver's own record, complete when the
        query ends; replaying it through :meth:`record` adds only what is missing
        (and journals it).
        """
        for progress in list(progresses or []):
            if self._attr(progress, "name") in (None, query_name):
                if self._attr(progress, "name") is None and isinstance(progress, dict):
                    progress = {**progress, "name": query_name}
                self.record(progress)

    def forget(self, query_name: str) -> None:
        with self._lock:
            self._closed.append(query_name)
            self._latest.pop(query_name, None)
            self._last_data.pop(query_name, None)
            self._totals.pop(query_name, None)
            # A window under a stable history key outlives the query: it is what
            # the next run of the node reads. One keyed by the query's own name
            # can only ever belong to it, so it goes with it.
            if self._history_key.pop(query_name, None) is None:
                self._trigger_ms.pop(query_name, None)
            stale_ids = [qid for qid, name in self._id_to_name.items() if name == query_name]
            for qid in stale_ids:
                self._id_to_name.pop(qid, None)


class DuctaProgressListener(StreamingQueryListener):  # type: ignore[misc]
    """Forwards Spark's streaming progress events into a :class:`StreamingProgressSink`.

    Registered once per SparkSession. All callbacks are wrapped so an error in
    the metrics path can never propagate back into the streaming engine.
    """

    def __init__(self, sink: StreamingProgressSink) -> None:
        self._sink = sink

    def onQueryStarted(self, event: Any) -> None:  # noqa: N802 (Spark API name)
        try:
            logger.debug(f"Streaming query started: {getattr(event, 'name', None)}")
        except Exception:  # noqa: BLE001 — ignored: a Spark listener must never break the stream
            pass

    def onQueryProgress(self, event: Any) -> None:  # noqa: N802 (Spark API name)
        progress = getattr(event, "progress", None)
        if progress is not None:
            self._sink.record(progress)

    def onQueryIdle(self, event: Any) -> None:  # noqa: N802 (Spark API name, 3.5+)
        # No-op: an idle query is not consuming CPU; nothing to record.
        pass

    def onQueryTerminated(self, event: Any) -> None:  # noqa: N802 (Spark API name)
        try:
            logger.debug(f"Streaming query terminated: {getattr(event, 'id', None)}")
        except Exception:  # noqa: BLE001 — ignored: a Spark listener must never break the stream
            pass
