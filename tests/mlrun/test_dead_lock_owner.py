"""A lock whose owner process died can be taken over."""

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


class TestDeadLockOwner:
    def test_a_fresh_lock_of_a_dead_process_is_taken_at_once(self, tmp_path):
        from tests.mlrun.test_concurrency import _find_unused_pid

        path = tmp_path / "x.lock"
        path.write_text(
            json.dumps(
                {
                    "pid": _find_unused_pid(),
                    "host": socket.gethostname(),
                    "acquired_at": time.time(),
                    "token": "orphan",
                }
            )
        )
        started = time.time()
        lock = FileLock(path, timeout=5.0)
        assert lock.acquire() is True
        assert time.time() - started < 2.0
        lock.release()

    def test_a_fresh_lock_of_another_host_still_waits(self, tmp_path):
        path = tmp_path / "x.lock"
        path.write_text(
            json.dumps(
                {"pid": 1, "host": "elsewhere", "acquired_at": time.time(), "token": "remote"}
            )
        )
        assert FileLock(path, timeout=0.3).acquire() is False
        assert os.path.exists(path)
