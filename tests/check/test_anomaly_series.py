"""anomaly_detection compares a run with the recent runs, not one row with another.

It used to divide the change of the mean by the spread of the *rows*: a mean 62 %
up, or half the values set to 0, stayed under z = 3 and passed. And once a real
change of level arrived, every later run failed for good.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ducta.check import ValidationPhaseRunner
from ducta.check.core import QualityChecksFailed
from ducta.check.storage import _decode_history_entry, _encode_history_entry

CONFIG = {"checks": {"anomaly_detection": {"columns": ["amount"]}}}


def _day(rng, scale=1.0, shift=0.0, zero_half=False, rows=5000):
    values = rng.uniform(0, 1000, rows) * scale + shift
    if zero_half:
        values[: rows // 2] = 0
    return pd.DataFrame({"amount": values})


def _run(runner, frame, config=CONFIG):
    """``True`` when the run passed, ``False`` when anomaly_detection failed it."""
    try:
        runner.run("orders", frame, config)
        return True
    except QualityChecksFailed:
        return False


@pytest.fixture
def runner(tmp_path):
    return ValidationPhaseRunner(workspace_path=str(tmp_path))


@pytest.fixture
def rng():
    return np.random.default_rng(0)


def test_a_mean_62_percent_up_is_caught_on_the_second_run(runner, rng):
    assert _run(runner, _day(rng))
    assert not _run(runner, _day(rng, scale=1.62))


def test_half_the_values_set_to_zero_is_caught(runner, rng):
    assert _run(runner, _day(rng))
    assert not _run(runner, _day(rng, zero_half=True))


def test_normal_days_pass_once_the_series_is_built(runner, rng):
    assert all(_run(runner, _day(rng)) for _ in range(12))


def test_a_one_off_spike_fails_and_does_not_move_the_norm(runner, rng):
    for _ in range(8):
        assert _run(runner, _day(rng))
    assert not _run(runner, _day(rng, scale=2.0))
    assert _run(runner, _day(rng))
    assert not _run(runner, _day(rng, scale=2.0))


def test_a_lasting_change_of_level_becomes_the_norm(runner, rng):
    """A level that changes for good fails its first runs, then is the new normal."""
    for _ in range(6):
        assert _run(runner, _day(rng))
    verdicts = [_run(runner, _day(rng, scale=2.0)) for _ in range(12)]
    assert not verdicts[0]
    assert all(verdicts[-4:]), verdicts


def test_runs_that_failed_for_another_reason_are_not_the_norm(runner, rng):
    config = {
        "checks": {
            "anomaly_detection": {"columns": ["amount"]},
            "range": {"column": "amount", "max": 1500},
        }
    }
    for _ in range(6):
        assert _run(runner, _day(rng), config)
    # Doubled AND out of range: these runs fail on range too, so they never enter
    # the series, and the doubled level stays an anomaly however long it lasts.
    for _ in range(8):
        with pytest.raises(QualityChecksFailed) as failure:
            runner.run("orders", _day(rng, scale=2.0), config)
        assert "anomaly_detection" in {r.check_name for r in failure.value.results if not r.passed}


def test_null_rate_is_compared_too(runner, rng):
    config = {"checks": {"anomaly_detection": {"columns": ["amount"], "metrics": ["null_rate"]}}}
    for _ in range(6):
        frame = _day(rng)
        frame.loc[frame.sample(frac=0.01, random_state=1).index, "amount"] = None
        assert _run(runner, frame, config)
    broken = _day(rng)
    broken.loc[: len(broken) // 3, "amount"] = None
    assert not _run(runner, broken, config)


def test_the_history_keeps_the_metrics_and_failed_checks(runner, rng):
    _run(runner, _day(rng))
    _run(runner, _day(rng, scale=3.0))
    history = runner.storage.load_history("orders")
    assert history[0]["metrics"]["amount"]["mean"] == pytest.approx(500, rel=0.05)
    assert history[0]["failed_checks"] == []
    assert history[1]["failed_checks"] == ["anomaly_detection"]


def test_unknown_metric_is_a_failed_check(runner, rng):
    config = {"checks": {"anomaly_detection": {"columns": ["amount"], "metrics": ["median"]}}}
    _run(runner, _day(rng), config)
    with pytest.raises(QualityChecksFailed) as failure:
        runner.run("orders", _day(rng), config)
    assert "Unknown anomaly metric" in failure.value.results[0].message


def test_a_table_history_round_trips_nested_entries():
    old = {"row_count": 3, "gate_action": "none"}
    new = {"row_count": 4, "metrics": {"a": {"mean": 1.0}}, "failed_checks": ["x"]}
    encoded = [_encode_history_entry(e) for e in (old, new)]
    assert all(isinstance(e["metrics"], str) for e in encoded)
    decoded = [_decode_history_entry(e) for e in encoded]
    assert decoded[1]["metrics"] == {"a": {"mean": 1.0}}
    assert decoded[1]["failed_checks"] == ["x"]
    assert decoded[0]["metrics"] == {}


def test_a_run_with_only_a_warning_still_builds_the_series(runner, rng):
    """Pre-commit review 2026-12-10: a WARNING failure kept every run out of the series,
    so anomaly_detection never left its first-run mode."""
    config = {
        "checks": {
            "anomaly_detection": {"columns": ["amount"]},
            "range": {"column": "amount", "max": 900, "severity": "warning"},
        }
    }
    for _ in range(8):
        assert _run(runner, _day(rng), config)  # range warns on every run
    history = runner.storage.load_history("orders")
    assert all(h["failed_checks"] == [] for h in history)
    assert not _run(runner, _day(rng, scale=2.0), config)  # the series exists: caught
