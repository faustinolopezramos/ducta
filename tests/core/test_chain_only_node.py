"""Re-running one pipeline or one node without what comes before it.

`ducta start -p X -n NODE` used to run every pipeline X depends on first, whole,
and only then that node — and `--node` turned chain reuse off. Fixing one node
or retraining one model re-ran ingestion, cleaning and gold. Now a node, a set
of nodes or `--only` runs the target alone and reads the upstream outputs as
they are; without them the chain runs as before. `plan_pipeline_chain` says what
a run would do, for `--dry-run`.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from ducta.core.executors.facade import PipelineExecutor
from ducta.core.settings import CoreSettings
from ducta.setting.dependency_inference import dataset_writers

PIPELINES = {
    "raw": {"type": "batch", "requires_dates": False, "nodes": ["ingest"]},
    "gold": {"type": "batch", "requires_dates": False, "nodes": ["aggregate"]},
    "model": {"type": "batch", "requires_dates": False, "nodes": ["features", "train"]},
}
NODES = {
    "ingest": {"input": ["src.events"], "output": ["raw.events"]},
    "aggregate": {"input": ["raw.events"], "output": ["gold.summary"]},
    "features": {"input": ["gold.summary"], "output": ["ml.features"]},
    "train": {"input": ["ml.features"], "output": ["ml.model"]},
}


def _executor() -> PipelineExecutor:
    executor = object.__new__(PipelineExecutor)
    executor.settings = CoreSettings()
    executor.context = SimpleNamespace(pipelines_config=PIPELINES, nodes_config=NODES)
    executor._batch_executor = MagicMock()
    executor._batch_executor.get_pipeline_config.side_effect = lambda name: PIPELINES[name]
    executor.run_pipeline = MagicMock(name="run_pipeline", return_value=MagicMock(ok=True))
    executor._reuse_materialized_global = False
    return executor


def _ran(executor) -> list:
    calls = executor.run_pipeline.call_args_list
    return [c.kwargs.get("pipeline_name", c.args[0] if c.args else None) for c in calls]


def test_without_options_the_whole_chain_runs():
    executor = _executor()

    executor.run_pipeline_chain("model")

    assert _ran(executor) == ["raw", "gold", "model"]


def test_a_node_runs_alone_without_the_pipelines_before_it():
    executor = _executor()

    executor.run_pipeline_chain("model", node_name="train", reuse_upstream=True)

    assert _ran(executor) == ["model"]
    assert executor.run_pipeline.call_args.args[1] == "train"


def test_only_runs_the_pipeline_without_the_pipelines_before_it():
    executor = _executor()

    executor.run_pipeline_chain("model", only=True)

    assert _ran(executor) == ["model"]
    assert executor.run_pipeline.call_args.args[1] is None


def test_the_plan_lists_the_chain_and_what_it_reuses():
    executor = _executor()
    executor._pipeline_is_up_to_date = lambda name, *_: name == "raw"

    assert executor.plan_pipeline_chain("model") == [
        ("raw", "run"),
        ("gold", "run"),
        ("model", "run"),
    ]
    assert executor.plan_pipeline_chain("model", reuse_upstream=True) == [
        ("raw", "reuse"),
        ("gold", "run"),
        ("model", "run"),
    ]
    assert executor.plan_pipeline_chain("model", only=True) == [("model", "run")]
    assert executor.plan_pipeline_chain("model", node_name="train") == [("model", "run")]


def test_the_plan_matches_the_run():
    executor = _executor()
    executor._pipeline_is_up_to_date = lambda name, *_: name == "raw"

    executor.run_pipeline_chain("model", reuse_upstream=True)

    assert _ran(executor) == ["gold", "model"]
    assert executor.reused_pipelines == ["raw"]


def test_dataset_writers_name_the_pipeline_and_node():
    assert dataset_writers(PIPELINES, NODES)["gold.summary"] == [("gold", "aggregate")]
    assert dataset_writers(PIPELINES, NODES)["ml.features"] == [("model", "features")]
