"""The MLOps bookkeeping around a run never fails the run.

``MLOpsExecutorIntegration`` logs artifacts, closes runs and loads the previous run's
input fingerprints; when the tracker or the environment capture breaks, the run goes on
and the problem is only logged. The normal lifecycle is in
test_mlops_integration_lifecycle.py.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ducta.core.ledger import ledger_for
from ducta.core.mlops_integration import MLOpsExecutorIntegration
from ducta.mlrun.experiment_tracking import ExperimentTracker, RunStatus
from ducta.mlrun.model_registry import ModelRegistry
from ducta.mlrun.storage import LocalStorageBackend


@pytest.fixture
def mlops(tmp_path, monkeypatch):
    storage = LocalStorageBackend(base_path=str(tmp_path / "mlops"))
    mlops_context = SimpleNamespace(
        experiment_tracker=ExperimentTracker(storage=storage),
        model_registry=ModelRegistry(storage=storage, validate_artifacts=False),
    )
    integration = MLOpsExecutorIntegration(mlops_context=mlops_context, auto_init=False)  # type: ignore[arg-type]
    monkeypatch.setattr(integration, "_capture_environment", lambda: None)
    return integration


def _run(mlops, pipeline="train.churn"):
    experiment_id = mlops.create_pipeline_experiment(pipeline, "batch")
    return experiment_id, mlops.start_pipeline_run(experiment_id, pipeline)


class _BrokenTracker:
    """Every call fails, as a tracker on an unreachable store would."""

    def __getattr__(self, name):
        def fail(*_a, **_k):
            raise OSError(f"{name}: store unreachable")

        return fail


class TestUnavailable:
    def test_without_a_tracker_the_accessors_say_so(self):
        integration = MLOpsExecutorIntegration(auto_init=False)
        assert not integration.is_available()
        with pytest.raises(RuntimeError, match="tracker accessed while unavailable"):
            _ = integration._tracker
        with pytest.raises(RuntimeError, match="registry accessed while unavailable"):
            _ = integration._registry

    def test_a_context_it_cannot_read_leaves_mlops_off(self, monkeypatch):
        from ducta.mlrun.config import MLOpsContext

        def broken(*_a, **_k):
            raise ValueError("bad mlops block")

        monkeypatch.setattr(MLOpsContext, "from_context", staticmethod(broken))
        integration = MLOpsExecutorIntegration(context=SimpleNamespace(), pipeline_name="p")
        assert integration.mlops_context is None
        assert not integration.is_available()

    def test_nothing_is_logged_or_ended_without_a_run(self, mlops):
        assert mlops.log_artifact("", "model.pkl") is None
        assert mlops.end_pipeline_run("") == {}


class TestArtifacts:
    def test_an_artifact_is_logged_and_kept_with_its_run(self, mlops, tmp_path):
        _, run_id = _run(mlops)
        model = tmp_path / "model.pkl"
        model.write_bytes(b"weights")
        mlops.node_artifacts[run_id] = []

        uri = mlops.log_artifact(run_id, str(model))

        assert uri is not None
        assert mlops.node_artifacts[run_id] == [uri]

    def test_a_tracker_that_fails_is_only_a_warning(self, mlops):
        mlops.mlops_context.experiment_tracker = _BrokenTracker()
        assert mlops.log_artifact("run-1", "model.pkl") is None


class TestEndingTheRun:
    def test_the_summary_and_the_final_metrics_are_kept(self, mlops):
        _, run_id = _run(mlops)
        mlops._tracker.log_metric(run_id, "auc", 0.8, step=0)
        mlops._tracker.log_metric(run_id, "auc", 0.9, step=1)

        final = mlops.end_pipeline_run(run_id, summary={"rows": 10, "note": "text is skipped"})

        assert final["auc"] == pytest.approx(0.9)
        assert final["summary_rows"] == pytest.approx(10.0)
        assert "summary_note" not in final
        assert mlops._tracker.get_run(run_id).status == RunStatus.COMPLETED

    def test_a_tracker_that_fails_while_ending_does_not_raise(self, mlops):
        mlops.mlops_context.experiment_tracker = _BrokenTracker()
        assert mlops.end_pipeline_run("run-1", summary={"rows": 1}) == {}


class TestPreviousFingerprints:
    def test_the_last_successful_run_s_inputs_are_loaded_for_the_policy(self, mlops):
        mlops.context = SimpleNamespace(
            global_config={"fingerprint_policy": "warn"}, pipelines_config={}, nodes_config={}
        )
        experiment_id, first = _run(mlops)
        previous = {"raw.orders": {"hash": "abc"}}
        mlops._tracker.log_parameter(first, "_input_fingerprints", json.dumps(previous))
        mlops._tracker.end_run(first, RunStatus.COMPLETED)

        _run(mlops)

        assert ledger_for(mlops.context).previous_input_fingerprints == previous

    def test_the_record_policy_loads_nothing(self, mlops):
        mlops.context = SimpleNamespace(global_config={}, pipelines_config={}, nodes_config={})
        experiment_id, first = _run(mlops)
        mlops._tracker.log_parameter(first, "_input_fingerprints", json.dumps({"a": 1}))
        mlops._tracker.end_run(first, RunStatus.COMPLETED)

        _run(mlops)

        assert ledger_for(mlops.context).previous_input_fingerprints == {}

    def test_a_tracker_that_cannot_list_runs_is_ignored(self, mlops):
        mlops.context = SimpleNamespace(
            global_config={"fingerprint_policy": "warn"}, pipelines_config={}, nodes_config={}
        )
        mlops.mlops_context.experiment_tracker = _BrokenTracker()
        mlops._stash_previous_fingerprints("exp", "p", "run-1")  # must not raise
        assert ledger_for(mlops.context).previous_input_fingerprints == {}


def test_an_environment_that_cannot_be_captured_is_skipped(monkeypatch):
    from ducta.mlrun.environment import EnvironmentSnapshot

    def broken(**_kw):
        raise OSError("pip not found")

    monkeypatch.setattr(EnvironmentSnapshot, "capture", staticmethod(broken))
    assert MLOpsExecutorIntegration(auto_init=False)._capture_environment() is None
