"""Stateful queries report their state; the plan warns about it.

The stream's second step (2026-11-16 review), on fakes without a JVM.

F1 automatic restarts, F2 stateful/source metrics, F3 sink compatibility and the
plan's state warning, F4 the sources Spark really reads. The same on a real Spark
session: tests/integration/test_streaming_review_2026_11_16_live.py.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from ducta.stream.journal import StreamRunJournal, summarize
from ducta.stream.node_state import derive_node_state
from ducta.stream.plan import plan_pipeline
from ducta.stream.progress_listener import StreamingProgressSink
from tests.stream.stream_restart_support import (
    _node,
    _start,
    make_manager,  # noqa: F401 — pytest fixtures, used by name
)


def _progress(**extra: Any) -> SimpleNamespace:
    base = dict(
        name="q",
        id="id-q",
        batchId=3,
        numInputRows=10,
        inputRowsPerSecond=1.0,
        processedRowsPerSecond=2.0,
        durationMs={"triggerExecution": 100},
        eventTime={},
        stateOperators=[],
        sources=[],
    )
    base.update(extra)
    return SimpleNamespace(**base)


class TestStateMetrics:
    def test_watermark_state_late_rows_and_lag(self):
        sink = StreamingProgressSink()
        sink.record(
            _progress(
                eventTime={"watermark": "2026-11-16T10:00:00.000Z", "max": "2026-11-16T10:00:05Z"},
                stateOperators=[
                    SimpleNamespace(
                        numRowsTotal=7, memoryUsedBytes=100, numRowsDroppedByWatermark=2
                    ),
                    SimpleNamespace(
                        numRowsTotal=3, memoryUsedBytes=50, numRowsDroppedByWatermark=1
                    ),
                ],
                sources=[
                    SimpleNamespace(
                        description="KafkaV2[Subscribe[events]]",
                        metrics={"maxOffsetsBehindLatest": "42", "avgOffsetsBehindLatest": "20"},
                    ),
                    SimpleNamespace(
                        description="DeltaSource[/t]", metrics={"numFilesOutstanding": "5"}
                    ),
                ],
            )
        )
        latest = sink.get_latest("q")
        assert latest["watermark"] == "2026-11-16T10:00:00.000Z"
        assert (latest["stateRows"], latest["stateMemoryBytes"], latest["lateRowsDropped"]) == (
            10,
            150,
            3,
        )
        assert latest["sourceLag"] == 42.0
        assert latest["sources"] == ["KafkaV2[Subscribe[events]]", "DeltaSource[/t]"]

        state = derive_node_state(
            "n",
            {"query_statuses": {"n": {"isActive": True}}, "progress_metrics": {"n": latest}},
        )
        assert (state.state_rows, state.late_rows_dropped, state.source_lag) == (10, 3, 42)
        assert state.watermark.startswith("2026-11-16") and len(state.sources) == 2

    def test_a_stateless_query_reports_none(self):
        sink = StreamingProgressSink()
        sink.record(_progress(eventTime=None, stateOperators=None, sources=None))
        latest = sink.get_latest("q")
        assert all(
            latest[k] is None
            for k in ("watermark", "stateRows", "lateRowsDropped", "sourceLag", "sources")
        )
        assert latest["numInputRows"] == 10  # the rest is untouched

    def test_the_journal_keeps_the_last_state_and_sums_late_rows(self, tmp_path):
        run = StreamRunJournal(str(tmp_path), "p", "r", "e", ["n"])
        for batch, (rows, late) in enumerate([(5, 1), (8, 0), (6, 2)]):
            run.record(
                "progress",
                {
                    "node": "n",
                    "batch_id": batch,
                    "rows": 10,
                    "state_rows": rows,
                    "late_rows_dropped": late,
                    "watermark": f"w{batch}",
                    "sources": ["a", "b"],
                },
            )
        totals = summarize(run.dir)["n"]
        assert (totals["state_rows"], totals["late_rows_dropped"], totals["watermark"]) == (
            6,
            3,
            "w2",
        )
        assert totals["sources"] == ["a", "b"]

    def test_the_manager_journals_them(self, make_manager, tmp_path):
        mgr = make_manager()
        eid = _start(mgr)
        qname = mgr.started[0].name
        mgr.progress_sink.record(
            _progress(
                name=qname,
                stateOperators=[
                    SimpleNamespace(numRowsTotal=4, memoryUsedBytes=1, numRowsDroppedByWatermark=1)
                ],
                sources=[SimpleNamespace(description="RateStreamV2", metrics={})] * 2,
            )
        )
        journal_dir = mgr.get_pipeline_status(eid)["journal_dir"]
        from pathlib import Path

        totals = summarize(Path(journal_dir))["n"]
        assert totals["state_rows"] == 4 and totals["late_rows_dropped"] == 1
        assert totals["sources"] == ["RateStreamV2", "RateStreamV2"]


class TestPlanStateWarning:
    def _plan(self, node, **gs):
        context = SimpleNamespace(
            global_config={"output_path": "/tmp/x", **gs}, output_path="/tmp/x", env="dev"
        )
        return plan_pipeline(context, "p", {"type": "streaming", "nodes": [node]})

    def test_a_stateful_node_without_partitions_is_warned(self):
        node = _node(
            "parquet", streaming={"watermark": {"column": "timestamp", "delay": "5 seconds"}}
        )
        plan = self._plan(node)
        assert any("partition count" in w for w in plan.warnings), plan.warnings
        assert not plan.errors

    @pytest.mark.parametrize(
        "node, gs",
        [
            (
                _node(
                    "parquet",
                    streaming={"watermark": {"column": "timestamp"}, "shuffle_partitions": 16},
                ),
                {},
            ),
            (
                _node("parquet", streaming={"watermark": {"column": "timestamp"}}),
                {"streaming_shuffle_partitions": 16},
            ),
            (_node("parquet"), {}),  # stateless
        ],
    )
    def test_no_warning_when_set_or_stateless(self, node, gs):
        assert not any("partition count" in w for w in self._plan(node, **gs).warnings)

    def test_the_plan_reports_an_unsupported_mode(self):
        plan = self._plan(_node("parquet", "update"))
        assert any("does not support output_mode" in e for e in plan.errors)
