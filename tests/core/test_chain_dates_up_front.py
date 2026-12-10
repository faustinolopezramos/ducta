"""A chain checks every pipeline's date window before it runs the first one.

Seen 2026-12-09: `report` (depends_on `etl`, no `requires_dates: false`) started
without dates ran all of `etl`, wrote gold, and only then failed with "Start date
is required" (exit 4). Alone, `report` failed at once (exit 2). Now the chain fails
like the single pipeline does, before anything is written, and says what to do.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ducta.core.errors import ConfigurationError
from ducta.core.executors.facade import PipelineExecutor
from ducta.core.settings import CoreSettings

PIPELINES = {
    "etl": {"type": "batch", "requires_dates": False, "nodes": {}},
    "report": {"type": "batch", "depends_on": ["etl"], "nodes": {}},
}


def _executor(pipelines, settings=None) -> PipelineExecutor:
    executor = object.__new__(PipelineExecutor)
    executor.settings = settings or CoreSettings()
    executor.context = SimpleNamespace(pipelines_config=pipelines, nodes_config={})
    executor._batch_executor = MagicMock()
    executor._batch_executor.get_pipeline_config.side_effect = lambda name: pipelines[name]
    executor.run_pipeline = MagicMock(name="run_pipeline")
    return executor


def test_a_downstream_pipeline_without_dates_stops_the_chain_before_step_one():
    executor = _executor(PIPELINES)

    with pytest.raises(ConfigurationError) as raised:
        executor.run_pipeline_chain("report")

    executor.run_pipeline.assert_not_called()
    message = str(raised.value)
    assert "'report'" in message
    assert "--start-date" in message and "requires_dates: false" in message


def test_with_dates_the_chain_runs():
    executor = _executor(PIPELINES)
    executor.run_pipeline.return_value = MagicMock(ok=True)

    executor.run_pipeline_chain(
        "report", start_date="2024-01-01", end_date="2024-01-31", rerun_all=True
    )

    assert [c.kwargs["pipeline_name"] for c in executor.run_pipeline.call_args_list] == [
        "etl",
        "report",
    ]


def test_dates_from_the_settings_count():
    settings = CoreSettings(start_date="2024-01-01", end_date="2024-01-31")
    executor = _executor(PIPELINES, settings)
    executor.run_pipeline.return_value = MagicMock(ok=True)

    executor.run_pipeline_chain("report", rerun_all=True)

    assert executor.run_pipeline.call_count == 2


def test_a_streaming_step_needs_no_dates():
    pipelines = {
        "events": {"type": "streaming", "nodes": {}},
        "report": {"type": "batch", "requires_dates": False, "depends_on": ["events"]},
    }
    executor = _executor(pipelines)
    executor.run_pipeline.return_value = MagicMock(ok=True)

    executor.run_pipeline_chain("report", rerun_all=True)

    assert executor.run_pipeline.call_count == 2
