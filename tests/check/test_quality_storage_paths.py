"""Quality results under a cloud root, and history files written atomically."""

from __future__ import annotations

import json
import time
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest

from ducta.check import QUALITY_CHECKS_REGISTRY, DFAdapter
from ducta.check.checks.distribution import DriftDetectionCheck
from ducta.check.checks.temporal import FreshnessCheck
from ducta.check.core import CheckSeverity, QualityConfigError
from ducta.check.engine import SanityPhaseRunner
from ducta.check.storage import ContextAwareStorageBackend, FileStorageBackend
from tests.check.test_validate_node_config import PIPELINE, _project


class TestCloudRoot:
    def _backend(self, tmp_path, fmt, base):
        context = SimpleNamespace(output_path=str(tmp_path))
        return ContextAwareStorageBackend(context, format=fmt, base_path=base)

    def test_a_cloud_uri_keeps_its_scheme(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        backend = self._backend(tmp_path, "parquet", "s3://bucket/quality")
        assert str(backend._dataset_dir("ds", "pipe")) == "s3://bucket/quality/pipe/ds"
        assert not (tmp_path / "s3:").exists()

    def test_json_cannot_go_to_the_cloud_and_says_so(self, tmp_path):
        with pytest.raises(QualityConfigError, match="parquet"):
            self._backend(tmp_path, "json", "s3://bucket/quality")

    def test_an_s3_output_path_is_not_collapsed(self, tmp_path, monkeypatch):
        from ducta.check.engine import ValidationPhaseRunner

        monkeypatch.chdir(tmp_path)
        context = SimpleNamespace(
            global_config={
                "output_path": "s3://bucket/out",
                "environment": "dev",
                "quality": {"output": {"format": "parquet"}},
            },
            output_path="s3://bucket/out",
        )
        runner = ValidationPhaseRunner(context=context)
        assert runner.workspace_path == "s3://bucket/out/dev/quality"

    def _runner(self, tmp_path, monkeypatch, output):
        from ducta.check.engine import ValidationPhaseRunner

        monkeypatch.chdir(tmp_path)
        context = SimpleNamespace(
            global_config={
                "output_path": "s3://bucket/out",
                "environment": "dev",
                "quality": {"output": output},
            },
            output_path="s3://bucket/out",
        )
        return ValidationPhaseRunner(context=context)

    def test_no_format_on_a_cloud_output_path_gets_parquet(self, tmp_path, monkeypatch):
        # JSON is the default format; a project that never chose one must not fail.
        runner = self._runner(tmp_path, monkeypatch, {})
        assert runner.storage.format == "parquet"

    def test_json_chosen_for_a_cloud_output_path_still_fails(self, tmp_path, monkeypatch):
        with pytest.raises(QualityConfigError, match="parquet"):
            self._runner(tmp_path, monkeypatch, {"format": "json"})


class TestHistoryIsAtomic:
    def test_a_torn_history_is_moved_aside_and_the_run_continues(self, tmp_path):
        backend = FileStorageBackend(str(tmp_path))
        backend.append_history("ds", {"score": 1.0})
        history = tmp_path / ".quality" / "_adhoc" / "ds" / "history.json"
        history.write_text('[{"score": 1.0}, {"sco')  # a process died mid-write

        assert backend.load_history("ds") is None  # no longer raises
        backend.append_history("ds", {"score": 0.5})

        assert [h["score"] for h in backend.load_history("ds")] == [0.5]
        assert list(history.parent.glob("history.json.corrupt-*"))

    def test_appends_accumulate_and_leave_no_temp_files(self, tmp_path):
        backend = FileStorageBackend(str(tmp_path))
        for score in (0.1, 0.2, 0.3):
            backend.append_history("ds", {"score": score})
        assert [h["score"] for h in backend.load_history("ds")] == [0.1, 0.2, 0.3]
        folder = tmp_path / ".quality" / "_adhoc" / "ds"
        assert not [p for p in folder.iterdir() if ".tmp-" in p.name]

    def test_an_append_error_reaches_the_report_warnings(self, tmp_path):
        from ducta.check.engine import ValidationPhaseRunner

        runner = ValidationPhaseRunner(workspace_path=str(tmp_path))
        runner.storage.append_history = MagicMock(side_effect=OSError("disk full"))
        report = runner.run("ds", pd.DataFrame({"a": [1]}), {"checks": {"empty_dataset": {}}})
        assert any("disk full" in w for w in report.persistence_warnings)

    def test_an_unreadable_non_json_history_is_not_overwritten(self, tmp_path):
        context = SimpleNamespace(output_path=str(tmp_path))
        backend = ContextAwareStorageBackend(context, format="csv", base_path=str(tmp_path / "q"))
        history_file = backend._dataset_dir("ds") / "history.csv"
        history_file.write_text("garbage")
        backend.load_history = lambda *a, **k: None  # a read error: None, like _read_with_io
        with pytest.raises(RuntimeError, match="could not be read"):
            backend.append_history("ds", {"score": 1.0})
        assert history_file.read_text() == "garbage"


def test_quality_tables_are_rewritten_with_their_new_columns(tmp_path, monkeypatch):
    """Pre-commit review 2026-12-10: a Delta history from before `metrics` and
    `failed_checks` refused every rewrite, and stopped growing after the upgrade."""
    from types import SimpleNamespace

    import ducta.gate.factories as factories
    from ducta.check.storage import ContextAwareStorageBackend

    seen = {}

    class _Writer:
        def write(self, df, path, config):
            seen.update(config)

    class _Factory:
        def __init__(self, context):
            pass

        def get_handler(self, fmt):
            return _Writer()

    monkeypatch.setattr(factories, "WriterFactory", _Factory)
    backend = ContextAwareStorageBackend(
        SimpleNamespace(output_path=str(tmp_path)), format="delta", base_path=str(tmp_path / "q")
    )
    monkeypatch.setattr(backend, "_to_dataframe", lambda data: data)
    backend.save_history([{"row_count": 1}], "orders")
    assert seen["mode"] == "overwrite" and seen["overwrite_schema"] is True
