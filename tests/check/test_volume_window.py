"""incremental_volume compares with the recent runs, not with every run ever kept.

After 30 loads of 1,000 rows and 30 of 10,000, a load of 4,000 (60 % below the
current size) passed at 72.7 % of the all-time mean.
"""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd

from ducta.check.checks.temporal import IncrementalVolumeCheck
from ducta.check.core import DFAdapter


def _run(rows, history, **config):
    adapter = DFAdapter(pd.DataFrame({"x": range(rows)}))
    cfg = SimpleNamespace(_history=history, **config)
    return IncrementalVolumeCheck().run(None, cfg, adapter, None)


def _passing(count, n):
    return [{"row_count": count, "gate_action": "none", "errors_count": 0}] * n


def test_a_drop_against_the_recent_size_fails_after_growth():
    result = _run(4000, _passing(1000, 30) + _passing(10_000, 30))
    assert not result.passed
    assert result.details["historical_median"] == 10_000
    assert result.details["runs_compared"] == 30


def test_the_window_is_configurable():
    history = _passing(1000, 30) + _passing(10_000, 5)
    assert _run(4000, history, window=30).passed  # median of 25×1000 and 5×10000
    assert not _run(4000, history, window=5).passed


def test_one_spike_does_not_move_the_median():
    history = _passing(1000, 9) + _passing(1_000_000, 1)
    assert _run(900, history).passed
