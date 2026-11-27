"""A hybrid certificate lists the table its stream wrote.

The stream's second step (2026-11-16 review), on fakes without a JVM.

F1 automatic restarts, F2 stateful/source metrics, F3 sink compatibility and the
plan's state warning, F4 the sources Spark really reads. The same on a real Spark
session: tests/integration/test_streaming_review_2026_11_16_live.py.
"""

from __future__ import annotations

from types import SimpleNamespace


class TestStreamSinkEvidence:
    """A hybrid certificate listed the batch tables and not the table its stream wrote,
    and still read evidence_complete=true."""

    def _context(self, spark, **outputs):
        return SimpleNamespace(
            global_config={"enable_data_fingerprinting": True},
            nodes_config={
                name: {"name": name, "output": spec, "streaming": {}}
                for name, spec in outputs.items()
            },
            spark=spark,
        )

    @staticmethod
    def _event(**states):
        return {"nodes": {name: {"state": state} for name, state in states.items()}}

    def test_a_file_sink_is_fingerprinted_under_the_streams_name(self, monkeypatch):
        from unittest.mock import MagicMock

        from ducta.core.executors.streaming import fingerprint_stream_sinks

        fake = MagicMock()
        fake.to_dict.return_value = {"filepath": "data/gold"}
        fake.details = {}
        seen = {}
        monkeypatch.setattr(
            "ducta.gate.fingerprinting.compute_fingerprint",
            lambda manager, **kw: seen.update(kw) or fake,
        )
        monkeypatch.setattr("ducta.gate.fingerprinting.delta_identity", lambda *a: {"v": 3})
        context = self._context(MagicMock(), enrich={"format": "delta", "path": "data/gold"})
        fingerprint_stream_sinks(context, self._event(enrich="stopped"))
        assert context._output_fingerprints == {"stream.enrich": {"filepath": "data/gold"}}
        assert seen["identifier"] == "data/gold" and seen["delta"] == {"v": 3}

    def test_failed_nodes_and_non_file_sinks_are_left_out(self, monkeypatch):
        from unittest.mock import MagicMock

        from ducta.core.executors.streaming import fingerprint_stream_sinks

        called = []
        monkeypatch.setattr(
            "ducta.gate.fingerprinting.compute_fingerprint",
            lambda *a, **k: called.append(1),
        )
        context = self._context(
            MagicMock(),
            broken={"format": "delta", "path": "p"},
            events={"format": "kafka", "options": {"topic": "t"}},
        )
        fingerprint_stream_sinks(context, self._event(broken="failed", events="stopped"))
        assert not called and not getattr(context, "_output_fingerprints", None)

    def test_a_sink_that_cannot_be_read_is_a_gap_not_silence(self, monkeypatch):
        from unittest.mock import MagicMock

        from ducta.core.executors.streaming import fingerprint_stream_sinks
        from ducta.core.ledger import ledger_for

        spark = MagicMock()
        spark.read.format.return_value.load.side_effect = RuntimeError("gone")
        context = self._context(spark, enrich={"format": "parquet", "path": "p"})
        fingerprint_stream_sinks(context, self._event(enrich="stopped"))
        assert any("enrich" in gap for gap in ledger_for(context).record_failures)

    def test_nothing_is_read_when_fingerprinting_is_off(self):
        from unittest.mock import MagicMock

        from ducta.core.executors.streaming import fingerprint_stream_sinks

        spark = MagicMock()
        context = self._context(spark, enrich={"format": "delta", "path": "p"})
        context.global_config["enable_data_fingerprinting"] = False
        fingerprint_stream_sinks(context, self._event(enrich="stopped"))
        spark.read.format.assert_not_called()
