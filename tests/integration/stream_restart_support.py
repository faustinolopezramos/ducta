"""Helpers shared by the tests that came from one module: test_streaming_restarts_live.py, test_streaming_state_metrics_live.py."""

from __future__ import annotations

import time
from types import SimpleNamespace

from ducta.stream import StreamingPipelineManager


def _manager(spark, tmp_path, **settings):
    context = SimpleNamespace(
        spark=spark,
        output_path=str(tmp_path),
        env="dev",
        global_config={
            "output_path": str(tmp_path),
            "streaming_health_interval_seconds": 0,
            "streaming_restart_backoff_seconds": 0.5,
            **settings,
        },
        pipelines_config={},
    )
    manager = StreamingPipelineManager(context)
    manager.events = []  # type: ignore[attr-defined]
    manager.add_listener(manager.events.append)  # type: ignore[attr-defined]
    return manager


def _node(tmp_path, name, transform=None, **streaming):
    node = {
        "name": name,
        "input": {"format": "rate", "options": {"rowsPerSecond": 10}},
        "output": {"format": "parquet", "path": str(tmp_path / name)},
        "streaming": {"trigger": {"type": "processing_time", "interval": "1 second"}, **streaming},
    }
    if transform:
        node["function"] = {"key": transform}
    return node


def _wait(predicate, timeout=60.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.25)
    return False
