"""When a chain skips an upstream pipeline as already materialized.

``_pipeline_is_up_to_date`` decides whether ``run_pipeline_chain`` reuses an ancestor's
outputs instead of running it. A wrong ``True`` feeds stale data downstream with exit 0,
so every way it can answer ``False`` is pinned here, plus the one way it answers ``True``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from ducta.core.executors.facade import PipelineExecutor
from ducta.core.results import PipelineRunResult
from ducta.core.settings import CoreSettings

FRESH_STATE = {
    "pipeline": "bronze",
    "start_date": "2026-01-01",
    "end_date": "2026-01-31",
    "config_fingerprint": "cfg",
    "code_fingerprint": "code",
}


class _Outputs:
    def __init__(self, materialized: List[str], mtimes: Dict[str, Optional[float]]):
        self.materialized = materialized
        self.mtimes = mtimes

    def is_output_materialized(self, out_key: str, env: Optional[str] = None) -> bool:
        return out_key in self.materialized

    def output_mtime(self, out_key: str, env: Optional[str] = None) -> Optional[float]:
        return self.mtimes.get(out_key)


class _Inputs:
    def __init__(self, mtime: Optional[float]):
        self.mtime = mtime

    def max_input_mtime(self, node_cfg: Dict[str, Any]) -> Optional[float]:
        return self.mtime


class _Batch:
    def __init__(self, pipelines, outputs: _Outputs, inputs: _Inputs):
        self.pipelines = pipelines
        self.output_manager = outputs
        self.input_loader = inputs

    def get_pipeline_config(self, name: str) -> Dict[str, Any]:
        return self.pipelines[name]


def _executor(
    *,
    pipeline: Optional[Dict[str, Any]] = None,
    state: Optional[Dict[str, Any]] = FRESH_STATE,
    write_mode: str = "overwrite",
    materialized: tuple = ("bronze_out",),
    output_mtime: Optional[float] = 200.0,
    input_mtime: Optional[float] = 100.0,
    staleness: bool = True,
    code_fp: Optional[str] = "code",
) -> PipelineExecutor:
    """A facade whose collaborators answer as a fully reusable pipeline would,
    except for the one thing a test changes."""
    bronze = pipeline if pipeline is not None else {"nodes": ["load"]}
    executor = object.__new__(PipelineExecutor)
    executor.settings = CoreSettings()
    executor.context = SimpleNamespace(
        nodes_config={"load": {"output": ["bronze_out"]}},
        output_config={"bronze_out": {"write_mode": write_mode}},
    )
    executor._staleness_check = staleness
    executor._batch_executor = _Batch(
        {"bronze": bronze},
        _Outputs(list(materialized), {"bronze_out": output_mtime}),
        _Inputs(input_mtime),
    )
    executor._load_chain_state = lambda _name: state
    executor._config_fingerprint = lambda: "cfg"
    executor._code_fingerprint = lambda _name: code_fp
    return executor


def _up_to_date(executor: PipelineExecutor) -> bool:
    return executor._pipeline_is_up_to_date("bronze", "2026-01-01", "2026-01-31")


class TestReusesOnlyWhenEverythingMatches:
    def test_outputs_from_the_same_dates_config_and_code_are_reused(self):
        assert _up_to_date(_executor()) is True

    def test_an_unknown_pipeline_is_run(self):
        executor = _executor()
        executor._batch_executor.pipelines = {}
        assert _up_to_date(executor) is False

    def test_a_streaming_pipeline_is_never_skipped(self):
        assert _up_to_date(_executor(pipeline={"type": "streaming", "nodes": ["load"]})) is False

    def test_an_output_that_appends_is_never_skipped(self):
        assert _up_to_date(_executor(write_mode="append")) is False


class TestDatesAndProvenance:
    def test_no_marker_means_run(self):
        assert _up_to_date(_executor(state=None)) is False

    def test_other_dates_mean_run(self):
        executor = _executor()
        assert executor._pipeline_is_up_to_date("bronze", "2026-02-01", "2026-02-28") is False

    def test_a_pipeline_without_dates_ignores_them_but_still_checks_provenance(self):
        dateless = {"nodes": ["load"], "requires_dates": False}
        assert _up_to_date(_executor(pipeline=dateless, state={**FRESH_STATE, "start_date": "x"}))
        assert not _up_to_date(_executor(pipeline=dateless, state=None))

    def test_changed_code_means_run(self):
        assert _up_to_date(_executor(code_fp="other")) is False


class TestOutputs:
    def test_a_pipeline_that_declares_no_output_is_run(self):
        executor = _executor()
        executor.context.nodes_config = {"load": {}}
        assert _up_to_date(executor) is False

    def test_an_output_that_is_not_there_is_run(self):
        assert _up_to_date(_executor(materialized=())) is False


class TestStaleness:
    def test_an_input_newer_than_the_output_means_run(self):
        assert _up_to_date(_executor(input_mtime=300.0, output_mtime=200.0)) is False

    def test_an_output_without_a_timestamp_means_run(self):
        assert _up_to_date(_executor(output_mtime=None)) is False

    def test_no_input_timestamp_keeps_the_reuse(self):
        assert _up_to_date(_executor(input_mtime=None)) is True

    def test_turned_off_it_ignores_newer_inputs(self):
        assert _up_to_date(_executor(input_mtime=300.0, staleness=False)) is True


class TestTheChainUsesTheDecision:
    @pytest.fixture
    def chain(self, monkeypatch):
        executor = _executor()
        silver = {"nodes": ["refine"], "depends_on": ["bronze"]}
        executor.context.pipelines_config = {"bronze": {"nodes": ["load"]}, "silver": silver}
        executor.context.nodes_config["refine"] = {"input": ["bronze_out"]}
        executor._batch_executor.pipelines["silver"] = silver
        executor._force_reuse = False
        executor._force_rerun_all = False
        executor._reuse_materialized_global = True
        ran: List[str] = []

        def run_pipeline(pipeline_name, *args, **kwargs):
            ran.append(pipeline_name)
            return PipelineRunResult(pipeline=pipeline_name)

        monkeypatch.setattr(executor, "run_pipeline", run_pipeline)
        return executor, ran

    def test_an_up_to_date_upstream_is_reused_not_run(self, chain):
        executor, ran = chain
        result = executor.run_pipeline_chain(
            "silver", start_date="2026-01-01", end_date="2026-01-31"
        )
        assert ran == ["silver"]
        assert result.reused_pipelines == ["bronze"]

    def test_rerun_all_runs_it_anyway(self, chain):
        executor, ran = chain
        result = executor.run_pipeline_chain(
            "silver", start_date="2026-01-01", end_date="2026-01-31", rerun_all=True
        )
        assert ran == ["bronze", "silver"]
        assert result.reused_pipelines == []
