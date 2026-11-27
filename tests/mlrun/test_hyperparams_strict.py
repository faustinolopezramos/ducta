"""A search configuration is as strict as the rest of the project: what it does not
understand is an error, never a value quietly replaced or ignored."""

from __future__ import annotations

import pytest

from ducta.mlrun.hyperparams import (
    HyperparamConfig,
    HyperparamConfigError,
    search_config_json_schema,
)
from ducta.mlrun.search import resolve_objective

SPACE = {"max_depth": [2, 4]}


def _config(**data):
    return HyperparamConfig.from_dict({"algorithm": "random", "search_space": SPACE, **data})


@pytest.mark.parametrize(
    "data, message",
    [
        ({"trials": 5}, "unknown search configuration key 'trials' — did you mean 'n_trials'?"),
        ({"n_trials": 0}, "n_trials must be a whole number >= 1, got 0"),
        ({"n_trials": True}, "n_trials must be a whole number"),
        ({"cv_folds": 1}, "cv_folds must be a whole number >= 2, got 1"),
        ({"objective": {"metric": "val_auc", "type": "maximise"}}, "did you mean 'maximize'?"),
        ({"objective": {"metric": "val_auc", "direction": "max"}}, "unknown objective key"),
        ({"objective": "val_auc"}, "objective must be {metric"),
        ({"search_space": {"d": {"min": 12, "max": 3}}}, "min (12) must be below max (3)"),
        ({"search_space": {"d": {"min": 1, "max": 3, "step": 0}}}, "step must be above 0"),
        ({"search_space": {"d": {"min": "a", "max": 3}}}, "min and max are numbers"),
    ],
)
def test_what_it_does_not_understand_is_an_error(data, message):
    with pytest.raises(HyperparamConfigError) as e:
        _config(**data)
    assert message in str(e.value)


def test_n_trials_left_out_keeps_the_algorithm_default():
    assert _config().n_trials == 30


def test_no_direction_is_assumed():
    # A missing objective used to read as "minimize": a sweep ranked by val_auc
    # named its worst run the best.
    assert _config().direction is None
    assert _config(objective={"metric": "val_auc"}).direction is None
    assert _config(objective={"metric": "rmse", "type": "MINIMIZE"}).direction == "minimize"


def test_search_refuses_to_guess_the_direction():
    with pytest.raises(HyperparamConfigError, match="objective.type is missing"):
        resolve_objective(_config(objective={"metric": "rmse"}))


def test_advice_names_a_test_metric_and_a_minimized_negated_score():
    assert (
        "test metric" in _config(objective={"metric": "test_auc", "type": "maximize"}).advice()[0]
    )
    neg = _config(objective={"metric": "neg_mean_squared_error", "type": "minimize"})
    assert "worst model" in neg.advice()[0]
    assert _config(objective={"metric": "val_auc", "type": "maximize"}).advice() == []


def test_the_editor_schema_lists_exactly_the_keys_the_loader_accepts():
    entry = search_config_json_schema()["additionalProperties"]
    assert set(entry["properties"]) == set(HyperparamConfig.KEYS)
    assert entry["properties"]["objective"]["properties"]["type"]["enum"] == [
        "maximize",
        "minimize",
    ]
