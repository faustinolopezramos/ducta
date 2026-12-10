"""Tracking records real training parameters and metrics, for any label values."""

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


@pytest.fixture
def storage(tmp_path):
    return LocalStorageBackend(base_path=str(tmp_path / "mlops"), enable_circuit_breaker=False)


@pytest.fixture
def registry(storage):
    return ModelRegistry(storage=storage, registry_path="model_registry", validate_artifacts=False)


@pytest.fixture
def tracker(storage):
    return ExperimentTracker(storage=storage, tracking_path="experiment_tracking")


class TestParametersAndMetricsFromRealTraining:
    def test_sequences_and_dicts_of_scalars_are_parameters(self):
        cleaned = validate_parameters(
            {"hidden_layer_sizes": (50, 20), "class_weight": {0: 1, 1: 5}, "alpha": 0.1}
        )
        assert cleaned == {
            "hidden_layer_sizes": [50, 20],
            "class_weight": {"0": 1, "1": 5},
            "alpha": 0.1,
        }
        json.dumps(cleaned)

    def test_numpy_scalars_become_plain_numbers(self):
        cleaned = validate_parameters({"n": np.int64(3), "lr": np.float32(0.5)})
        assert not isinstance(cleaned["n"], np.generic)
        assert not isinstance(cleaned["lr"], np.generic)
        metrics = validate_metrics({"f1": np.float32(0.25), "n": np.int64(4)})
        assert metrics == {"f1": 0.25, "n": 4.0}
        assert not any(isinstance(v, np.generic) for v in metrics.values())

    def test_an_arbitrary_object_is_still_rejected(self):
        with pytest.raises(InvalidParameterError):
            validate_parameters({"model": object()})
        with pytest.raises(InvalidParameterError):
            validate_parameters({"nested": [[[[[1]]]]]})

    def test_a_tracker_logs_numpy_metrics(self, tracker):
        exp = tracker.create_experiment("e")
        run = tracker.start_run(experiment_id=exp.experiment_id, name="r")
        tracker.log_metric(run.run_id, "acc", np.float32(0.5))
        tracker.log_metric(run.run_id, "n", np.int64(3))
        tracker.end_run(run.run_id)
        stored = tracker.get_run(run.run_id)
        assert [m.value for m in stored.metrics["acc"].get_all()] == [0.5]

    def test_a_model_with_a_tuple_hyperparameter_is_registered(self, registry, tmp_path):
        artifact = tmp_path / "a.bin"
        artifact.write_bytes(b"x")
        version = registry.register_model(
            name="mlp",
            artifact_path=str(artifact),
            artifact_type="model",
            framework="sklearn",
            hyperparameters={"hidden_layer_sizes": (50,), "n": np.int64(3)},
        )
        assert version.metadata.hyperparameters == {"hidden_layer_sizes": [50], "n": 3}


class TestDatabricksLog:
    def test_the_storage_log_does_not_need_a_base_path(self):
        from types import SimpleNamespace

        from ducta.mlrun.config import _resolve_component_storage

        volume = SimpleNamespace(catalog="c", schema="s", volume_name="v")
        got = _resolve_component_storage(
            SimpleNamespace(), "Tracker", "tracking", "tracking_path", "x", None, volume, {}
        )
        assert got is volume


class TestBinaryMetricsWithAnyLabels:
    @pytest.mark.parametrize("labels", [("no", "yes"), (0, 2), (-1, 3)])
    def test_the_greater_label_is_the_positive_class(self, labels):
        from sklearn.linear_model import LogisticRegression

        from ducta.mlrun.training import _evaluate

        rng = np.random.default_rng(0)
        x = rng.normal(size=(80, 2))
        y = np.where(x[:, 0] > 0, labels[1], labels[0])
        model = LogisticRegression().fit(x, y)
        scores = _evaluate(model, x, y, "classification")
        assert scores["f1"] > 0.8 and 0.5 < scores["auc"] <= 1.0
