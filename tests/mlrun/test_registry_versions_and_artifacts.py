"""Registry versions are never reused; run artifacts and deletion stay consistent."""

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


def _register(registry, tmp_path, content: bytes, name="m"):
    artifact = tmp_path / f"a_{content!r}.bin"
    artifact.write_bytes(content)
    return registry.register_model(
        name=name, artifact_path=str(artifact), artifact_type="model", framework="sklearn"
    )


class TestVersionNumbersAreNeverReused:
    def test_deleting_the_newest_version_does_not_free_its_number(self, registry, tmp_path):
        v1 = _register(registry, tmp_path, b"1")
        v2 = _register(registry, tmp_path, b"2")
        registry.delete_model_version("m", v2.version)
        v3 = _register(registry, tmp_path, b"3")
        assert (v1.version, v2.version, v3.version) == (1, 2, 3)
        assert v3.model_id == v1.model_id

    def test_deleting_every_version_keeps_the_numbering_and_the_id(self, registry, tmp_path):
        v1 = _register(registry, tmp_path, b"1")
        registry.delete_model_version("m", v1.version)
        again = _register(registry, tmp_path, b"2")
        assert again.version == 2
        assert again.model_id == v1.model_id

    def test_a_registry_without_a_counter_learns_it_on_delete(self, registry, tmp_path, storage):
        _register(registry, tmp_path, b"1")
        v2 = _register(registry, tmp_path, b"2")
        storage.delete(registry._counters_path())  # a registry written before the counter
        registry.delete_model_version("m", v2.version)
        assert _register(registry, tmp_path, b"3").version == 3


class TestRunArtifactsAndDeletion:
    def test_two_artifacts_of_a_run_keep_their_own_files(self, tracker, tmp_path):
        exp = tracker.create_experiment("e")
        run = tracker.start_run(experiment_id=exp.experiment_id, name="r")
        a, b = tmp_path / "a.txt", tmp_path / "b.txt"
        a.write_text("A")
        b.write_text("B")
        uri_a = tracker.log_artifact(run.run_id, str(a))
        uri_b = tracker.log_artifact(run.run_id, str(b))
        assert uri_a != uri_b
        out = tmp_path / "out"
        tracker.storage.read_artifact(uri_a, str(out / "a.txt"))
        assert (out / "a.txt").read_text() == "A"

    def test_a_deleted_run_leaves_no_trace_in_a_metric_search(self, tracker):
        exp = tracker.create_experiment("e")
        ids = []
        for score in (0.9, 0.8):
            run = tracker.start_run(experiment_id=exp.experiment_id, name=f"r{score}")
            tracker.log_metric(run.run_id, "acc", score)
            tracker.end_run(run.run_id)
            ids.append(run.run_id)
        assert set(tracker.search_runs(exp.experiment_id, {"acc": (">", 0.5)})) == set(ids)

        tracker.delete_run(ids[0])

        assert tracker.search_runs(exp.experiment_id, {"acc": (">", 0.5)}) == [ids[1]]
        metrics_dir = tracker.storage._get_full_path(
            f"experiment_tracking/metrics/{exp.experiment_id}"
        )
        assert not list(metrics_dir.glob(f"{ids[0]}_metrics*"))
