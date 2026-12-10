"""Hyperparameter search ranges: integer, float and log ranges as written."""

from __future__ import annotations

import json
import os
import socket
import sys
import time

import numpy as np
import pandas as pd
import pytest

from ducta.mlrun.concurrency import FileLock
from ducta.mlrun.exceptions import InvalidParameterError
from ducta.mlrun.experiment_tracking import ExperimentTracker
from ducta.mlrun.hyperparams import HyperparamConfig, IntegerRange
from ducta.mlrun.model_registry import ModelRegistry
from ducta.mlrun.search import RandomSearch
from ducta.mlrun.storage import LocalStorageBackend
from ducta.mlrun.validators import validate_metrics, validate_parameters


@pytest.fixture(autouse=True)
def _no_stub_modules(monkeypatch):
    # same guard as tests/mlrun/test_training.py: sklearn trips over stub polars/pyspark
    for name in ("polars", "pyspark", "pyspark.sql"):
        module = sys.modules.get(name)
        if module is not None and getattr(module, "__file__", None) is None:
            monkeypatch.delitem(sys.modules, name)


class TestIntegerRanges:
    def _config(self, **space):
        return HyperparamConfig.from_dict(
            {
                "algorithm": "random",
                "n_trials": 30,
                "objective": {"metric": "f1", "type": "maximize"},
                "search_space": space,
            }
        )

    def test_a_whole_number_range_samples_whole_numbers(self):
        search = RandomSearch(self._config(n={"min": 50, "max": 300}), seed=1)
        values = []
        while (params := search.ask()) is not None:
            values.append(params["n"])
        assert all(isinstance(v, int) and not isinstance(v, np.generic) for v in values)
        assert all(50 <= v <= 300 for v in values)

    def test_a_float_range_still_samples_floats(self):
        search = RandomSearch(self._config(lr={"min": 0.01, "max": 0.5}), seed=1)
        assert isinstance(search.ask()["lr"], float)

    def test_step_and_log_are_honoured(self):
        stepped = IntegerRange(10, 50, step=10)
        assert {stepped.rvs(random_state=i) for i in range(100)} <= {10, 20, 30, 40, 50}
        logged = IntegerRange(1, 1000, log=True)
        sample = [logged.rvs(random_state=i) for i in range(300)]
        assert all(1 <= v <= 1000 for v in sample)
        assert sum(v < 32 for v in sample) > 100  # log-uniform leans low

    def test_the_distribution_works_with_randomized_search_cv(self):
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.model_selection import RandomizedSearchCV

        rng = np.random.default_rng(0)
        x = rng.normal(size=(60, 2))
        y = (x[:, 0] > 0).astype(int)
        space = self._config(n_estimators={"min": 2, "max": 6}).build_distributions()
        search = RandomizedSearchCV(
            RandomForestClassifier(random_state=0), space, n_iter=3, cv=2, random_state=0
        )
        search.fit(x, y)
        assert isinstance(search.best_params_["n_estimators"], int)


def test_a_float_max_makes_a_float_range():
    config = HyperparamConfig(algorithm="random", search_space={"x": {"min": 1, "max": 1.5}})
    assert not config._is_int_range(config.search_space["x"])


def test_whole_endpoints_stay_a_whole_number_range():
    config = HyperparamConfig(algorithm="random", search_space={"n": {"min": 50, "max": 300}})
    assert config._is_int_range(config.search_space["n"])


@pytest.mark.parametrize(
    "spec", [{"min": 0, "max": 10, "log": True}, {"min": 0.0, "max": 1.0, "log": True}]
)
def test_a_log_range_from_zero_is_refused_up_front(spec):
    from ducta.mlrun.hyperparams import HyperparamConfigError

    with pytest.raises(HyperparamConfigError, match="log range"):
        HyperparamConfig(algorithm="random", search_space={"x": spec})
