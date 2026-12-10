"""The spec ``ducta profile`` proposes passes on the next normal day.

With the default strictness it failed one: a range on the order id (yesterday's
maximum is today's first new id) and a maximum equal to the one observed. And its
``duplicates`` covered every key column at once, so a repeated order_id with a new
timestamp passed.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ducta.check.core import DFAdapter
from ducta.check.engine import execute_check
from ducta.check.profiling import infer_spec, profile_dataset


def _orders(start, rng, rows=5000):
    return pd.DataFrame(
        {
            "order_id": range(start, start + rows),
            "customer": rng.integers(1, 800, rows),
            "status": rng.choice(["paid", "refunded", "cancelled"], rows, p=[0.9, 0.05, 0.05]),
            "amount": rng.normal(100, 10, rows).round(2),
        }
    )


def _failures(spec, frame):
    adapter = DFAdapter(frame)
    return [
        name
        for name, config in spec["checks"].items()
        if not execute_check(name, config, frame, adapter).passed
    ]


@pytest.fixture
def spec():
    return infer_spec(profile_dataset(_orders(0, np.random.default_rng(2))))


def test_the_spec_passes_the_next_normal_day(spec):
    assert _failures(spec, _orders(5000, np.random.default_rng(5))) == []


def test_no_range_on_a_key_column(spec):
    assert "range_order_id" not in spec["checks"]
    assert "range_amount" in spec["checks"]


def test_bounds_leave_a_margin_and_do_not_go_negative(spec):
    amount = spec["checks"]["range_amount"]
    customer = spec["checks"]["range_customer"]
    assert amount["max"] > 130  # observed max ~135, margin on top
    assert customer["min"] == 0.0  # observed 1, never below 0


def test_strict_keeps_the_observed_bounds():
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 3.0]})
    checks = infer_spec(profile_dataset(frame), "strict")["checks"]
    assert (checks["range_x"]["min"], checks["range_x"]["max"]) == (1.0, 3.0)


def test_each_key_gets_its_own_uniqueness_check():
    frame = pd.DataFrame({"order_id": range(10), "ts": pd.date_range("2026-01-01", periods=10)})
    checks = infer_spec(profile_dataset(frame))["checks"]
    assert checks["duplicates_order_id"]["columns"] == ["order_id"]
    assert checks["duplicates_ts"]["columns"] == ["ts"]
    repeated = frame.assign(order_id=[0] * 2 + list(range(2, 10)))
    assert "duplicates_order_id" in _failures({"checks": checks}, repeated)


def test_a_short_category_list_becomes_accepted_values(spec):
    entry = spec["checks"]["accepted_values_status"]
    assert entry["values"] == ["cancelled", "paid", "refunded"]
    typo = _orders(5000, np.random.default_rng(5))
    typo.loc[0, "status"] = "PAID"
    assert "accepted_values_status" in _failures(spec, typo)


def test_no_accepted_values_when_the_list_is_long_or_the_rows_few():
    many = pd.DataFrame({"c": [f"v{i % 40}" for i in range(400)]})
    few = pd.DataFrame({"c": ["a", "b", "c", "a"]})
    assert not any(
        k.startswith("accepted_values") for k in infer_spec(profile_dataset(many))["checks"]
    )
    assert not any(
        k.startswith("accepted_values") for k in infer_spec(profile_dataset(few))["checks"]
    )


def test_a_missing_value_is_not_an_accepted_category():
    frame = pd.DataFrame({"c": ["a", "b", None] * 20})
    values = infer_spec(profile_dataset(frame))["checks"]["accepted_values_c"]["values"]
    assert values == ["a", "b"]
