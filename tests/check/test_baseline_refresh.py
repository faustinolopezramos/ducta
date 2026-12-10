"""The baseline is dated and renewed: it no longer stays the first run's for good."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from ducta.check import ValidationPhaseRunner
from ducta.check.baseline import BASELINE_META_KEY, DEFAULT_BASELINE_MAX_AGE_DAYS
from ducta.check.core import QualityChecksFailed, QualityConfigError

CONFIG = {"checks": {"row_count": {"min": 1}}}


def _runner(tmp_path, days=None):
    quality = {} if days is None else {"baseline_max_age_days": days}
    context = SimpleNamespace(
        global_config={"output_path": str(tmp_path), "environment": "dev", "quality": quality},
        spark=None,
    )
    return ValidationPhaseRunner(context=context)


def _age(runner, days):
    baseline = runner.storage.load_baseline("orders")
    when = datetime.now(timezone.utc) - timedelta(days=days)
    baseline[BASELINE_META_KEY]["created_at"] = when.isoformat()
    runner.storage.save_baseline(baseline, "orders")


def _created(runner):
    return runner.storage.load_baseline("orders")[BASELINE_META_KEY]["created_at"]


def test_the_baseline_is_dated_and_keeps_number_deciles(tmp_path):
    runner = _runner(tmp_path)
    runner.run("orders", pd.DataFrame({"amount": range(100), "cat": ["a", "b"] * 50}), CONFIG)
    baseline = runner.storage.load_baseline("orders")
    assert baseline[BASELINE_META_KEY]["rows"] == 100
    assert len(baseline["amount"]["quantiles"]) == 9
    assert sum(baseline["amount"]["bin_shares"]) == pytest.approx(1.0)
    assert baseline["cat"]["value_counts"] == {"a": 50, "b": 50}


def test_an_old_baseline_is_renewed_by_a_passing_run(tmp_path):
    runner = _runner(tmp_path)
    runner.run("orders", pd.DataFrame({"amount": [1, 2, 3]}), CONFIG)
    _age(runner, DEFAULT_BASELINE_MAX_AGE_DAYS + 1)
    before = _created(runner)
    runner.run("orders", pd.DataFrame({"amount": [7, 8, 9]}), CONFIG)
    assert _created(runner) != before
    assert runner.storage.load_baseline("orders")["amount"]["mean"] == 8


def test_a_young_baseline_is_kept(tmp_path):
    runner = _runner(tmp_path)
    runner.run("orders", pd.DataFrame({"amount": [1, 2, 3]}), CONFIG)
    before = _created(runner)
    runner.run("orders", pd.DataFrame({"amount": [7, 8, 9]}), CONFIG)
    assert _created(runner) == before


def test_a_failing_run_does_not_renew_it(tmp_path):
    runner = _runner(tmp_path)
    runner.run("orders", pd.DataFrame({"amount": [1, 2, 3]}), CONFIG)
    _age(runner, 90)
    before = _created(runner)
    with pytest.raises(QualityChecksFailed):
        runner.run("orders", pd.DataFrame({"amount": []}), CONFIG)
    assert _created(runner) == before


def test_zero_keeps_the_first_baseline(tmp_path):
    runner = _runner(tmp_path, days=0)
    runner.run("orders", pd.DataFrame({"amount": [1, 2, 3]}), CONFIG)
    _age(runner, 3650)
    before = _created(runner)
    runner.run("orders", pd.DataFrame({"amount": [7, 8, 9]}), CONFIG)
    assert _created(runner) == before


def test_a_baseline_from_an_earlier_version_is_renewed(tmp_path):
    runner = _runner(tmp_path)
    runner.storage.save_baseline({"amount": {"mean": 2.0, "std": 1.0}}, "orders")
    runner.run("orders", pd.DataFrame({"amount": [7, 8, 9]}), CONFIG)
    baseline = runner.storage.load_baseline("orders")
    assert BASELINE_META_KEY in baseline
    assert "quantiles" in baseline["amount"]


@pytest.mark.parametrize("value", [-1, "soon"])
def test_a_bad_setting_is_a_config_error(tmp_path, value):
    with pytest.raises(QualityConfigError, match="baseline_max_age_days"):
        _runner(tmp_path, days=value)


def test_the_project_schema_accepts_the_setting():
    from ducta.setting.schemas import QualityGlobalConfig

    assert QualityGlobalConfig(baseline_max_age_days=7).baseline_max_age_days == 7
    with pytest.raises(ValueError):
        QualityGlobalConfig(baseline_max_age_days=-1)


def test_an_old_baseline_is_not_renewed_from_data_that_drifted(tmp_path):
    """Pre-commit review 2026-12-10: drift at WARNING passed the gate, and the renewal
    made the drifted data the reference, hiding the drift from the next run on."""
    config = {"checks": {"drift_detection": {"columns": ["status"], "severity": "warning"}}}
    runner = _runner(tmp_path)
    paid = pd.DataFrame({"status": ["paid"] * 90 + ["open"] * 10})
    runner.run("orders", paid, config)
    _age(runner, DEFAULT_BASELINE_MAX_AGE_DAYS + 1)
    before = _created(runner)
    shifted = pd.DataFrame({"status": ["paid"] * 10 + ["open"] * 90})
    report = runner.run("orders", shifted, config)
    assert not report.passed  # drift found, at WARNING
    assert _created(runner) == before
    runner.run("orders", paid, config)  # back to normal: now it is renewed
    assert _created(runner) != before
