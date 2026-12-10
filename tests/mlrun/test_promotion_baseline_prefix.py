"""compare_to: baseline with a partition-prefixed metric (pre-commit review 2026-12-10).

train_with_search records ``val_auc``/``test_auc`` next to ``baseline_auc``; the gate
looked up ``baseline_val_auc`` and refused every promotion.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ducta.mlrun.exceptions import PromotionGateError
from ducta.mlrun.model_registry import ModelRegistry, PromotionPolicy


def _candidate(**metrics):
    return SimpleNamespace(version=3, metadata=SimpleNamespace(metrics=metrics))


def _gate(candidate, **policy):
    registry = ModelRegistry.__new__(ModelRegistry)  # the gate reads only its arguments
    policy = PromotionPolicy(compare_to="baseline", **policy)
    registry._check_promotion_gate("churn", candidate, policy)


def test_a_prefixed_metric_finds_its_short_baseline():
    _gate(_candidate(val_auc=0.81, baseline_auc=0.5), metric="val_auc", min_delta=0.1)


def test_it_still_fails_when_the_model_does_not_beat_it():
    with pytest.raises(PromotionGateError, match="FAIL"):
        _gate(_candidate(val_auc=0.52, baseline_auc=0.5), metric="val_auc", min_delta=0.1)


def test_an_exact_baseline_name_wins_and_none_at_all_is_still_refused():
    _gate(_candidate(val_auc=0.8, baseline_val_auc=0.7, baseline_auc=0.9), metric="val_auc")
    with pytest.raises(PromotionGateError, match="baseline_val_auc"):
        _gate(_candidate(val_auc=0.8), metric="val_auc")
