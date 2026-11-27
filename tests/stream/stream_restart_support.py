"""Helpers shared by the tests that came from one module: test_stream_plan_hybrid.py, test_stream_restarts.py, test_stream_sink_compatibility.py, test_stream_sink_evidence.py, test_stream_state_metrics.py."""

from __future__ import annotations

from typing import Any, List, Optional

import pytest

from ducta.stream.pipeline_manager import StreamingPipelineManager

NODE = {"name": "n", "input": {"format": "rate"}, "output": {"format": "console"}}


class FakeQuery:
    def __init__(self, name: str) -> None:
        self.name = name
        self.id = name
        self._active = True
        self._error: Optional[Exception] = None
        self.lastProgress = None

    def isActive(self) -> bool:
        return self._active

    def stop(self) -> None:
        self._active = False

    def die(self, message: str = "boom") -> None:
        self._error = RuntimeError(message)
        self._active = False

    def awaitTermination(self, timeout: Any = None) -> bool:
        return not self._active

    def exception(self) -> Optional[Exception]:
        return self._error


@pytest.fixture
def make_manager(tmp_path):
    managers: List[StreamingPipelineManager] = []

    def make(**settings: Any) -> StreamingPipelineManager:
        context = {
            "global_config": {
                "streaming_health_interval_seconds": 0,
                "streaming_restart_backoff_seconds": 0.05,
                **settings,
            },
            "output_path": str(tmp_path),
            "env": "dev",
        }
        mgr = StreamingPipelineManager(context)
        started: List[FakeQuery] = []

        def start(node_config, execution_id, pipeline_name):
            if getattr(mgr, "fail_starts", 0):
                mgr.fail_starts -= 1
                raise RuntimeError("cannot start")
            query = FakeQuery(f"{pipeline_name}_{node_config['name']}_{execution_id}")
            started.append(query)
            return query

        mgr.query_manager.create_and_start_query = start
        mgr.started = started  # type: ignore[attr-defined]
        mgr.events = []  # type: ignore[attr-defined]
        mgr.add_listener(mgr.events.append)  # type: ignore[attr-defined]
        managers.append(mgr)
        return mgr

    yield make
    for mgr in managers:
        mgr.shutdown()


def _start(mgr: StreamingPipelineManager, nodes=None) -> str:
    eid = mgr.start_pipeline("p", {"type": "streaming", "nodes": nodes or [NODE]})
    assert mgr.wait_for_pipeline_started(eid, timeout=5)
    return eid


def _node(fmt="parquet", mode=None, trigger=None, **extra):
    streaming = {}
    if mode:
        streaming["output_mode"] = mode
    if trigger:
        streaming["trigger"] = trigger
    output = {"format": fmt}
    if fmt in ("parquet", "json", "csv", "delta"):
        output["path"] = "/tmp/out"
    if fmt == "kafka":
        output["options"] = {"kafka.bootstrap.servers": "h:9092", "topic": "t"}
    node = {"name": "agg", "input": {"format": "rate"}, "output": output, "streaming": streaming}
    node.update(extra)
    return node
