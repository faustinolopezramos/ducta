"""QualityService edge cases."""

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


class TestServiceFixes:
    def test_the_summary_trend_is_the_scores(self, tmp_path):
        from ducta.check.service import QualityService

        backend = FileStorageBackend(str(tmp_path))
        for score in (0.5, 0.75):
            backend.append_history("ds", {"score": score})
        backend.save_report({"score": 0.75, "passed": True}, "r1", "ds")
        summary = QualityService.get_summary(workspace=str(tmp_path), storage=backend)
        assert summary[0]["trend"] == [0.5, 0.75]

    def test_a_named_instance_is_validated_by_its_type(self, tmp_path):
        from ducta.check.service import QualityService

        root = _project(tmp_path, extra="orders_nulls: {type: null_rate, columns: [order_id]}")
        assert QualityService.validate_node_config("clean", root)["valid"]

        bad = _project(tmp_path / "bad", extra="orders_nulls: {type: zzz_unknown}")
        result = QualityService.validate_node_config("clean", bad)
        assert not result["valid"] and "type 'zzz_unknown'" in result["errors"][0]
