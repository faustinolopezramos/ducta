"""Model storage finds suffixless paths, and only dataframe writes retry."""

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


class TestStorageExtensions:
    def test_a_suffixless_path_is_found_by_every_operation(self, storage):
        storage.write_json({"a": 1}, "foo")
        assert storage.exists("foo")
        assert storage.read_json("foo") == {"a": 1}
        storage.write_dataframe(pd.DataFrame({"x": [1]}), "frame")
        assert storage.read_dataframe("frame")["x"].tolist() == [1]
        storage.delete("foo")
        assert not storage.exists("foo")

    def test_a_missing_path_is_still_missing(self, storage):
        assert not storage.exists("nope")
        with pytest.raises(FileNotFoundError):
            storage.read_json("nope")


def test_write_dataframe_keeps_its_retry_and_the_path_helper_has_none():
    # Inserting _resolve_existing under the decorator moved the retry off write_dataframe.
    assert hasattr(LocalStorageBackend.write_dataframe, "__wrapped__")
    assert not hasattr(LocalStorageBackend._resolve_existing, "__wrapped__")
