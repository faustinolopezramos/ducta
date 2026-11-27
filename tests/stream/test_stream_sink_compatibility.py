"""Output modes a sink cannot take are refused before the stream starts.

The stream's second step (2026-11-16 review), on fakes without a JVM.

F1 automatic restarts, F2 stateful/source metrics, F3 sink compatibility and the
plan's state warning, F4 the sources Spark really reads. The same on a real Spark
session: tests/integration/test_streaming_review_2026_11_16_live.py.
"""

from __future__ import annotations

import pytest

from ducta.stream.exceptions import StreamingValidationError
from ducta.stream.validators import StreamingValidator
from tests.stream.stream_restart_support import _node


class TestSinkCompatibility:
    @pytest.mark.parametrize(
        "fmt, mode",
        [
            ("parquet", "update"),
            ("json", "complete"),
            ("csv", "update"),
            ("delta", "update"),
            ("memory", "update"),
        ],
    )
    def test_a_mode_the_native_sink_refuses(self, fmt, mode):
        with pytest.raises(StreamingValidationError, match="does not support output_mode"):
            StreamingValidator().validate_streaming_node_config(_node(fmt, mode))

    def test_update_on_a_file_sink_points_at_merge(self):
        with pytest.raises(StreamingValidationError, match="output.mode: merge"):
            StreamingValidator().validate_streaming_node_config(_node("delta", "update"))

    @pytest.mark.parametrize(
        "node",
        [
            _node("delta", "complete"),
            _node("kafka", "update"),
            _node("console", "complete"),
            _node("parquet", "append"),
            # Through foreachBatch every mode is fine.
            _node("parquet", "update", quarantine={"reject_when": "value < 0"}),
            _node(
                "delta",
                "update",
                output={"format": "delta", "path": "/t", "mode": "merge", "merge": {"keys": ["k"]}},
            ),
        ],
    )
    def test_what_spark_accepts_passes(self, node):
        StreamingValidator().validate_streaming_node_config(node)

    @pytest.mark.parametrize(
        "node, why",
        [
            (
                _node("parquet", trigger={"type": "continuous", "interval": "1 second"}),
                "writes only to",
            ),
            (
                _node(
                    "parquet",
                    trigger={"type": "continuous", "interval": "1 second"},
                    data_quality={"checks": [{"type": "not_null", "column": "v"}]},
                ),
                "per micro-batch",
            ),
            (
                _node(
                    "kafka",
                    trigger={"type": "continuous", "interval": "1 second"},
                    streaming={
                        "trigger": {"type": "continuous", "interval": "1 second"},
                        "watermark": {"column": "timestamp", "delay": "5 seconds"},
                    },
                ),
                "event-time state",
            ),
        ],
    )
    def test_what_the_continuous_trigger_cannot_do(self, node, why):
        with pytest.raises(StreamingValidationError, match=why):
            StreamingValidator().validate_streaming_node_config(node)

    def test_continuous_to_kafka_passes(self):
        StreamingValidator().validate_streaming_node_config(
            _node("kafka", trigger={"type": "continuous", "interval": "1 second"})
        )
