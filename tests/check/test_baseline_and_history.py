"""Baselines, auto-tuned thresholds and the quality history.

Regressions for the 2026-11-12 review of ducta.check: one test per finding.

Each test failed on the code before the fix (see the review's reproduction scripts).
"""

import json
import types
from pathlib import Path

import pandas as pd
import pytest

from ducta.check import ValidationPhaseRunner
from ducta.check.checks.temporal import IncrementalVolumeCheck
from ducta.check.core import DFAdapter
from ducta.check.profiles import QualityProfile, apply_auto_tune
from ducta.check.service import QualityService
from ducta.check.storage import (
    HISTORY_MAX_ENTRIES,
    ContextAwareStorageBackend,
    FileStorageBackend,
    _sanitize_dataset_name,
)
from tests.check.engine_support import _config


def _baseline_file(workspace) -> Path:
    found = list(Path(workspace).rglob("baseline.json"))
    return found[0] if found else None


class TestBaselineFromAPassingRun:
    CFG = {
        "checks": {
            "range": {"column": "amount", "min": 0, "max": 1000},
            "anomaly_detection": {"columns": ["amount"]},
        },
        "quality_gate": {"max_errors": 0},
    }

    def test_a_blocked_first_run_does_not_become_the_baseline(self, tmp_path):
        from ducta.check import QualityGateBlocked

        bad = pd.DataFrame({"amount": [900_000.0, 950_000.0] * 50})
        with pytest.raises(QualityGateBlocked):
            ValidationPhaseRunner(workspace_path=str(tmp_path)).run("orders", bad, self.CFG)
        assert _baseline_file(tmp_path) is None

        good = pd.DataFrame({"amount": [100.0, 120.0, 90.0] * 30})
        report = ValidationPhaseRunner(workspace_path=str(tmp_path)).run("orders", good, self.CFG)
        assert report.passed
        saved = json.loads(_baseline_file(tmp_path).read_text())
        assert saved["amount"]["mean"] == pytest.approx(103.33, rel=1e-3)

    def test_an_unreadable_baseline_is_reported_and_not_overwritten(self, tmp_path):
        runner = ValidationPhaseRunner(workspace_path=str(tmp_path))
        saved = []
        runner.storage.load_baseline = lambda *a: (_ for _ in ()).throw(OSError("throttled"))
        runner.storage.save_baseline = lambda *a, **k: saved.append(a)
        report = runner.run("d", pd.DataFrame({"a": [1.0, 2.0]}), {"checks": {}})
        assert saved == []
        assert report.persistence_warnings == ["Could not read the baseline: throttled"]


class TestAutoTuneKeepsAnExplicitThreshold:
    class Storage:
        def load_history(self, *a):
            return [{"score": 0.5, "errors_count": 0, "gate_action": "pass"}] * 6

    PROFILE = QualityProfile("p", {}, auto_tune=True)

    def test_on_the_node(self):
        gate = {"score_threshold": 0.95}
        assert apply_auto_tune(self.PROFILE, gate, "d", self.Storage()) is gate

    def test_on_the_global_gate(self):
        tuned = apply_auto_tune(
            self.PROFILE, None, "d", self.Storage(), global_gate_cfg={"score_threshold": 0.9}
        )
        assert tuned is None

    def test_tunes_when_nobody_chose_one(self):
        assert apply_auto_tune(self.PROFILE, {}, "d", self.Storage()) == {"score_threshold": 0.475}


def test_incremental_volume_ignores_blocked_and_failed_runs():
    history = [{"row_count": 0, "gate_action": "block"}] * 3
    history += [{"row_count": 0, "errors_count": 2}] * 2
    history += [{"row_count": 1000, "gate_action": "pass", "errors_count": 0}] * 5
    adapter = DFAdapter(pd.DataFrame({"a": range(300)}))
    result = IncrementalVolumeCheck().run(None, _config(_history=history), adapter, None)
    assert not result.passed
    assert result.details["historical_median"] == 1000.0


def test_get_score_does_not_invent_a_sanity_score(tmp_path):
    report = ValidationPhaseRunner(workspace_path=str(tmp_path)).run(
        "t", pd.DataFrame({"a": [1]}), {"checks": {"empty_dataset": {}}}
    )
    score = QualityService.get_score(report.run_id, workspace=str(tmp_path))
    assert score["sanity_score"] is None
    assert score["dq_score"] == 1.0


def test_dataset_names_with_a_separator_do_not_collide(tmp_path):
    assert _sanitize_dataset_name("raw/orders") == "raw__orders"
    assert _sanitize_dataset_name("../../etc") == "etc"
    with pytest.raises(ValueError):
        _sanitize_dataset_name("../..")
    storage = FileStorageBackend(str(tmp_path))
    assert storage._dataset_path("raw/orders") != storage._dataset_path("gold/orders")


class TestStrictStateReads:
    @pytest.fixture
    def backend(self, tmp_path):
        ctx = types.SimpleNamespace(
            spark=None, global_config={"output_path": str(tmp_path)}, output_path=str(tmp_path)
        )
        return ContextAwareStorageBackend(ctx, format="parquet", base_path=str(tmp_path / "q"))

    def test_a_missing_history_is_none(self, backend, monkeypatch):
        class Reader:
            def read(self, *a):
                raise FileNotFoundError("nothing there")

        monkeypatch.setattr(
            "ducta.gate.factories.ReaderFactory.get_handler", lambda self, fmt: Reader()
        )
        assert backend.load_history("d") is None

    def test_a_failed_history_read_aborts_the_append(self, backend, monkeypatch):
        class Reader:
            def read(self, *a):
                raise ConnectionError("throttled")

        written = []
        monkeypatch.setattr(
            "ducta.gate.factories.ReaderFactory.get_handler", lambda self, fmt: Reader()
        )
        monkeypatch.setattr(backend, "_write_with_io", lambda data, path: written.append(data))
        with pytest.raises(ConnectionError):
            backend.append_history("d", {"row_count": 1})
        assert written == []


def test_history_keeps_the_most_recent_entries(tmp_path):
    storage = FileStorageBackend(str(tmp_path))
    path = storage._dataset_path("d") / "history.json"
    path.write_text(json.dumps([{"i": i} for i in range(HISTORY_MAX_ENTRIES)]))
    storage.append_history("d", {"i": "new"})
    history = json.loads(path.read_text())
    assert len(history) == HISTORY_MAX_ENTRIES
    assert history[0] == {"i": 1} and history[-1] == {"i": "new"}
