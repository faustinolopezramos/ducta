"""The adaptive trigger ignores idle progress reports.

Regressions for the 2026-10-24 review of ``ducta.stream``.

Each class pins one defect that was reproduced before it was fixed. Queries are
fakes (anything with ``isActive``/``stop``/``awaitTermination``), so the manager
runs without a JVM.
"""

from __future__ import annotations

from ducta.stream.progress_listener import StreamingProgressSink
from ducta.stream.trigger_scheduler import TriggerScheduler
from ducta.stream.validators import StreamingValidator
from tests.stream.stream_config_support import context  # noqa: F401 — pytest fixtures, used by name


class TestAdaptiveIgnoresIdleReports:
    def test_idle_reports_do_not_shrink_the_interval(self, context):
        sink = StreamingProgressSink()
        sink.register_history_key("q", "p::n")
        for i in range(3):
            sink.record(
                {
                    "name": "q",
                    "batchId": i,
                    "numInputRows": 10,
                    "durationMs": {"triggerExecution": 20000},
                }
            )
        for _ in range(30):
            sink.record(
                {
                    "name": "q",
                    "batchId": 2,
                    "numInputRows": 0,
                    "durationMs": {"triggerExecution": 5},
                }
            )
        context["global_config"]["streaming_adaptive_max_interval_seconds"] = 120
        trigger = TriggerScheduler(context, StreamingValidator(), sink).configure_trigger(
            {"type": "adaptive"}, "q2", "p::n"
        )
        assert trigger == {"processingTime": "30.000 seconds"}
