"""The quality gate fails closed: an error is never a pass.

Regressions for the 2026-11-12 review of ducta.check: one test per finding.

Each test failed on the code before the fix (see the review's reproduction scripts).
"""

import types

import pandas as pd
import pytest

from ducta.check import QualityChecksFailed, SanityPhaseRunner, ValidationPhaseRunner
from ducta.check.core import QualityConfigError, QualityEngineError


class TestDataQualityDoesNotFailOpen:
    @pytest.fixture
    def executor(self, tmp_path):
        from ducta.core.execution.quality import QualityCheckExecutor

        ctx = types.SimpleNamespace(
            global_config={"output_path": str(tmp_path), "environment": "dev"},
            output_path=str(tmp_path),
            spark=None,
        )
        return QualityCheckExecutor(ctx)

    def test_a_misspelled_severity_fails_the_node(self, executor):
        dq = {"checks": {"null_rate": {"columns": ["id"], "severity": "warnig"}}}
        with pytest.raises(QualityConfigError):
            executor.run_dq_checks(pd.DataFrame({"id": [1]}), {"data_quality": dq}, "n")

    def test_an_output_the_checks_cannot_read_fails_the_node(self, executor):
        dq = {"checks": {"empty_dataset": {}}}
        with pytest.raises(QualityEngineError):
            executor.run_dq_checks({"not": "a dataframe"}, {"data_quality": dq}, "n")


class TestFailFastYieldsToTheGate:
    DF = pd.DataFrame({"id": [1, None]})
    CHECKS = {"null_rate": {"columns": ["id"], "threshold": 0.0}}

    def test_warn_only_gate_lets_the_node_continue(self, tmp_path):
        cfg = {"checks": self.CHECKS, "quality_gate": {"behavior": "warn_only"}}
        runner = ValidationPhaseRunner(workspace_path=str(tmp_path), fail_fast=True)
        report = runner.run("d", self.DF, cfg)
        assert not report.passed

    def test_a_disabled_gate_still_fails_on_errors(self, tmp_path):
        cfg = {"checks": self.CHECKS, "quality_gate": {"enabled": False}}
        runner = ValidationPhaseRunner(workspace_path=str(tmp_path), fail_fast=True)
        with pytest.raises(QualityChecksFailed):
            runner.run("d", self.DF, cfg)


def test_a_storage_error_on_fail_fast_abort_keeps_the_check_failure(tmp_path):
    runner = ValidationPhaseRunner(workspace_path=str(tmp_path), fail_fast=True)
    runner.storage.save_report = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
    cfg = {"checks": {"empty_dataset": {}}}
    with pytest.raises(QualityChecksFailed):
        runner.run("d", pd.DataFrame({"a": []}), cfg)


def test_sanity_and_validation_share_one_check_executor(tmp_path):
    """S5: both phases resolve `type:` and `severity:` the same way."""
    df = pd.DataFrame({"x": []})
    entry = {"no_rows": {"type": "empty_dataset", "severity": "warning"}}
    sanity = SanityPhaseRunner(fail_fast=False).run_node_checks(
        [df], {"sanity_checks": {"checks": entry}}, "n"
    )
    dq = ValidationPhaseRunner(workspace_path=str(tmp_path)).run("n", df, {"checks": entry})
    for report in (sanity, dq):
        (result,) = report.results
        assert (result.check_name, result.severity.value, result.passed) == (
            "no_rows",
            "WARNING",
            False,
        )
