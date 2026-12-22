"""What a data scientist sees around a run: experiments by name, the best trial,
scores in the registry listing, the closing summary line, the split from ml_context."""

import pandas as pd
import pytest

from ducta.console import mlops_commands as mc
from ducta.mlrun.config import DEFAULT_REGISTRY_PATH, DEFAULT_TRACKING_PATH
from ducta.mlrun.experiment_tracking import ExperimentTracker
from ducta.mlrun.model_registry import ModelRegistry
from ducta.mlrun.storage import LocalStorageBackend


@pytest.fixture(autouse=True)
def _no_stub_modules(monkeypatch):
    # Other test packages install stub `polars`/`pyspark` modules; sklearn inspects
    # sys.modules and fails on a stub (as in test_persist_promote).
    import sys

    for name in ("polars", "pyspark", "pyspark.sql"):
        module = sys.modules.get(name)
        if module is not None and getattr(module, "__file__", None) is None:
            monkeypatch.delitem(sys.modules, name)


@pytest.fixture
def store(tmp_path):
    return str(tmp_path / "mlops")


def _tracker(store):
    return ExperimentTracker(
        storage=LocalStorageBackend(base_path=store), tracking_path=DEFAULT_TRACKING_PATH
    )


def _registry(store):
    return ModelRegistry(
        storage=LocalStorageBackend(base_path=store), registry_path=DEFAULT_REGISTRY_PATH
    )


def _runs(store, scores, sweep=None):
    tracker = _tracker(store)
    exp = tracker.create_experiment("churn_model")
    for score in scores:
        run = tracker.start_run(exp.experiment_id, tags={"sweep_id": sweep} if sweep else None)
        tracker.log_metric(run.run_id, "val_auc", score)
        tracker.end_run(run.run_id)
    return exp.experiment_id


def _register(store, tmp_path, content, metrics, tags=None):
    artifact = tmp_path / f"m{content}.bin"
    artifact.write_bytes(content.encode())
    return _registry(store).register_model(
        name="churn",
        artifact_path=str(artifact),
        artifact_type="model",
        framework="sklearn",
        metrics=metrics,
        tags=tags,
    )


class TestExperimentRuns:
    def test_an_experiment_is_found_by_its_name_and_shows_its_scores(self, store, capsys):
        _runs(store, [0.81, 0.92])
        assert mc.experiment_runs("churn_model", store) == 0
        out = capsys.readouterr().out
        assert "val_auc" in out and "0.9200" in out and "0.8100" in out

    def test_sweep_keeps_only_that_searchs_trials(self, store, capsys):
        _runs(store, [0.7], sweep="s-1")
        assert mc.experiment_runs("churn_model", store, sweep_id="s-2") == 0
        assert "No runs found" in capsys.readouterr().out

    def test_an_unknown_name_lists_the_experiments_there_are(self, store, monkeypatch):
        _runs(store, [0.7])
        seen = []
        monkeypatch.setattr(mc.logger, "error", lambda message, *a: seen.append(message))
        assert mc.experiment_runs("churn", store) != 0
        assert any("experiments: churn_model" in m for m in seen)

    def test_compare_last_takes_the_newest_runs(self, store, capsys):
        _runs(store, [0.6, 0.7, 0.8])
        assert mc.experiment_compare([], store, last=2, experiment="churn_model") == 0
        out = capsys.readouterr().out
        assert "Comparison of 2 runs" in out and "0.8" in out and "0.6" not in out


class TestRegistryListingAndSearchWinner:
    def test_model_list_shows_the_validation_score_and_marks_trials(self, store, tmp_path, capsys):
        _register(store, tmp_path, "a", {"val_auc": 0.91, "test_auc": 0.9})
        _register(store, tmp_path, "b", {"val_auc": 0.95}, tags={"sweep_id": "s-1"})
        assert mc.model_list(store) == 0
        out = capsys.readouterr().out
        assert "val_auc 0.910" in out and "val_auc 0.950" in out and "trial s-1" in out

    def test_the_search_winner_is_the_best_version_of_that_search(
        self, store, tmp_path, monkeypatch
    ):
        _register(store, tmp_path, "a", {"val_auc": 0.99})  # not a trial of this search
        _register(store, tmp_path, "b", {"val_auc": 0.80}, tags={"sweep_id": "s-1"})
        best = _register(store, tmp_path, "c", {"val_auc": 0.90}, tags={"sweep_id": "s-1"})
        monkeypatch.setattr(mc, "_resolve_storage_path", lambda *a: store)
        assert mc.search_winner("s-1", "val_auc", "maximize") == ("churn", best.version, 0.90)
        assert mc.search_winner("s-1", "val_auc", "minimize")[2] == 0.80
        assert mc.search_winner("s-9", "val_auc", "maximize") is None


class TestTheSearchHintNeverPromotesAWorseModel:
    """UX/DX review 2026-12-17: the search's last line proposed `ducta model promote`
    for a trial worse than Production, which the gate then refused (exit 4)."""

    def test_production_score_reads_the_version_in_production(self, store, tmp_path, monkeypatch):
        from ducta.mlrun.model_registry import ModelStage

        _register(store, tmp_path, "a", {"val_auc": 0.80})
        prod = _register(store, tmp_path, "b", {"val_auc": 0.95})
        _registry(store).promote_model("churn", prod.version, ModelStage.PRODUCTION)
        monkeypatch.setattr(mc, "_resolve_storage_path", lambda *a: store)

        assert mc.production_score("churn", "val_auc") == (prod.version, 0.95)

    def test_no_production_is_none(self, store, tmp_path, monkeypatch):
        _register(store, tmp_path, "a", {"val_auc": 0.80})
        monkeypatch.setattr(mc, "_resolve_storage_path", lambda *a: store)

        assert mc.production_score("churn", "val_auc") is None

    @pytest.mark.parametrize(
        "production, promotes", [((2, 0.95), False), ((2, 0.80), True), (None, True)]
    )
    def test_the_hint_compares_with_production(self, monkeypatch, production, promotes):
        from types import SimpleNamespace

        from ducta.console.commands import execution_cmds

        lines = []
        monkeypatch.setattr(mc, "search_winner", lambda *a: ("churn", 7, 0.90))
        monkeypatch.setattr(mc, "production_score", lambda *a: production)
        monkeypatch.setattr(execution_cmds.logger, "success", lambda m, *a: lines.append(m))
        monkeypatch.setattr(execution_cmds.logger, "info", lambda m, *a: lines.append(m))
        cmd = SimpleNamespace(config=SimpleNamespace(env="dev", pipeline="churn_model"))

        execution_cmds.ExecutionCommands._announce_search_winner(cmd, "s-1", "val_auc", "maximize")

        assert any("promote it with" in m for m in lines) is promotes
        assert any("nothing to promote" in m for m in lines) is not promotes


class TestRunSummaryLine:
    def test_it_says_where_the_version_went_and_its_score(self):
        from ducta.reporting import describe_registered_model

        line = describe_registered_model(
            {
                "name": "m",
                "version": 2,
                "promoted_to": "Production",
                "metrics": {"test_auc": 0.9, "val_auc": 0.93},
            }
        )
        assert line == "Model m v2 → Production · val_auc 0.930"

    def test_an_unchanged_model_says_so(self):
        from ducta.reporting import describe_registered_model

        assert "unchanged: same artifact as v1" in describe_registered_model(
            {"name": "m", "version": 1, "unchanged": True}
        )


def test_split_dataframe_takes_the_split_and_seed_from_ml_context():
    from ducta.core.ml_context import MLNodeContext
    from ducta.mlrun import split_dataframe

    df = pd.DataFrame({"x": range(100), "y": [0, 1] * 50})
    split = {"method": "random", "test_size": 0.2, "val_size": 0.2}
    a = split_dataframe(df, MLNodeContext(split=split, node_seed=3))
    b = split_dataframe(df, split, default_seed=3)
    assert [len(p) for p in a] == [60, 20, 20]
    assert all(x.index.equals(y.index) for x, y in zip(a, b, strict=True))


class TestFromANotebook:
    def _production_model(self, store, monkeypatch):
        from types import SimpleNamespace

        from sklearn.linear_model import LogisticRegression

        from ducta.core.ml_context import MLNodeContext
        from ducta.mlrun import notebook, persist_model
        from ducta.mlrun.config import StorageBackendFactory

        model = LogisticRegression().fit([[0.0], [1.0], [2.0], [3.0]], [0, 0, 1, 1])
        mlops = SimpleNamespace(model_registry=_registry(store), promotion_policy=None)
        persist_model(model, MLNodeContext(mlops_context=mlops), "churn", promote="production")
        monkeypatch.setattr(notebook, "_context", lambda path, env: object())
        monkeypatch.setattr(
            StorageBackendFactory, "resolve_mlops_path", staticmethod(lambda *a, **k: store)
        )
        return notebook

    def test_load_model_gives_productions_version_ready_to_predict(self, store, monkeypatch):
        notebook = self._production_model(store, monkeypatch)
        model = notebook.load_model("churn", trust=True)
        assert list(model.predict([[0.0], [3.0]])) == [0, 1]

    def test_a_pickle_is_not_loaded_without_trust(self, store, monkeypatch):
        from ducta.mlrun.serving import ServingError

        notebook = self._production_model(store, monkeypatch)
        with pytest.raises(ServingError, match="executes"):
            notebook.load_model("churn")

    def test_read_dataset_names_the_datasets_when_one_is_unknown(self, monkeypatch):
        from types import SimpleNamespace

        from ducta.gate import notebook
        from ducta.setting.project import loader

        context = SimpleNamespace(input_config={"customers": {}, "silver.churn.features": {}})
        monkeypatch.setattr(loader, "load_project", lambda path, env: context)
        with pytest.raises(KeyError, match="customers, silver.churn.features"):
            notebook.read_dataset("silver.features")
