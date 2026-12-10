"""A declared sanity gate turns off fail-fast; if it never evaluates, nothing is lost."""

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


class TestSanityGateThatDoesNotDecide:
    """A declared gate turns off fail-fast; if it never evaluates, nothing may be lost."""

    FAILING = {"row_count": {"min": 1000}}

    def _run(self, gate):
        from ducta.check.core import QualityChecksFailed  # noqa: F401

        runner = SanityPhaseRunner(fail_fast=True)
        node = {"sanity_checks": {"checks": self.FAILING, "sanity_gate": gate}}
        return runner.run_node_checks([pd.DataFrame({"id": [1, 2, 3]})], node, "n")

    def test_a_disabled_gate_does_not_hide_the_error(self):
        from ducta.check.core import QualityCheckError

        with pytest.raises(QualityCheckError):
            self._run({"enabled": False})

    def test_a_gate_that_cannot_be_evaluated_fails_the_node(self):
        with pytest.raises(QualityConfigError):
            self._run({"max_errors": None})

    def test_a_gate_that_evaluates_still_decides(self):
        report = self._run({"behavior": "warn_only", "max_errors": 0})
        assert report.gate_decided and not report.passed
