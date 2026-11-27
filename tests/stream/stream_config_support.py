"""Helpers shared by the tests that came from one module: test_adaptive_trigger_idle.py, test_query_stop_during_startup.py, test_stream_config_spellings.py."""

from __future__ import annotations

import pytest

from ducta.stream.pipeline_manager import StreamingPipelineManager

NODE = {"name": "n", "input": {"format": "rate"}, "output": {"format": "console"}}


@pytest.fixture
def context(tmp_path):
    return {"global_config": {}, "output_path": str(tmp_path), "env": "dev"}


@pytest.fixture
def manager(context):
    mgr = StreamingPipelineManager(context)
    yield mgr
    mgr.shutdown()
