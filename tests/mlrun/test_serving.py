"""Serving: resolving, verifying, loading and applying a registered model."""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

from ducta.mlrun.model_registry import ModelRegistry, ModelStage
from ducta.mlrun.serving import (
    ModelCache,
    ServingError,
    artifact_digest,
    predict,
    prepare_model,
    resolve_model,
    score,
)
from ducta.mlrun.storage import LocalStorageBackend
from ducta.setting.project.schema import ModelRef

sklearn = pytest.importorskip("sklearn")
joblib = pytest.importorskip("joblib")


@pytest.fixture(autouse=True)
def _no_stub_modules(monkeypatch):
    # tests/gate, tests/stream and tests/setting install stub `polars`/`pyspark`
    # modules when the real ones are not installed or not yet imported; sklearn
    # and MLflow inspect whatever is in sys.modules and fail on a stub.
    for name in ("polars", "pyspark", "pyspark.sql"):
        module = sys.modules.get(name)
        if module is not None and getattr(module, "__file__", None) is None:
            monkeypatch.delitem(sys.modules, name)


def _frame(n=40):
    return pd.DataFrame(
        {"x": [float(i) for i in range(n)], "y": [int(i >= n // 2) for i in range(n)]}
    )


@pytest.fixture
def registry(tmp_path):
    storage = LocalStorageBackend(base_path=str(tmp_path / "mlops"), enable_circuit_breaker=False)
    return ModelRegistry(storage=storage, registry_path="model_registry", validate_artifacts=False)


def _register(registry, tmp_path, *, c=1.0, name="clf", input_schema=None):
    from sklearn.linear_model import LogisticRegression

    df = _frame()
    model = LogisticRegression(C=c).fit(df[["x"]], df["y"])
    path = tmp_path / f"{name}-{c}.joblib"
    joblib.dump(model, path)
    return registry.register_model(
        name=name,
        artifact_path=str(path),
        artifact_type="sklearn",
        framework="sklearn",
        input_schema=input_schema if input_schema is not None else {"x": "double"},
        trust_artifact_source=True,
    )


def _ref(**kw):
    base = {"name": "clf", "stage": "production", "trust_artifact": True}
    return ModelRef.model_validate({**base, **kw})


class TestResolution:
    def test_a_stage_is_pinned_to_the_version_in_it(self, registry, tmp_path):
        _register(registry, tmp_path, c=1.0)
        v2 = _register(registry, tmp_path, c=2.0)
        registry.promote_model("clf", v2.version, ModelStage.PRODUCTION)

        resolved = resolve_model(_ref(), registry=registry)

        assert (resolved.version, resolved.stage_at_resolution) == (2, "production")
        assert resolved.framework == "sklearn"

    def test_an_exact_version(self, registry, tmp_path):
        _register(registry, tmp_path, c=1.0)
        _register(registry, tmp_path, c=2.0)
        resolved = resolve_model(_ref(stage=None, version=1), registry=registry)
        assert resolved.version == 1

    def test_an_empty_stage_says_what_to_do(self, registry, tmp_path):
        _register(registry, tmp_path)
        with pytest.raises(ServingError, match="no stage production.*promote"):
            resolve_model(_ref(), registry=registry)

    def test_no_registry(self):
        with pytest.raises(ServingError, match="no model registry"):
            resolve_model(_ref(), registry=None)


class TestVerificationAndLoading:
    def test_registration_records_the_artifact_hash(self, registry, tmp_path):
        mv = _register(registry, tmp_path)
        assert mv.artifact_sha256 == artifact_digest(tmp_path / "clf-1.0.joblib")
        reread = registry.get_model_version("clf", mv.version)
        assert reread.artifact_sha256 == mv.artifact_sha256

    def test_a_pickle_is_not_loaded_without_trust(self, registry, tmp_path):
        mv = _register(registry, tmp_path)
        registry.promote_model("clf", mv.version, ModelStage.PRODUCTION)
        with pytest.raises(ServingError, match="trust_artifact: true"):
            prepare_model(
                _ref(trust_artifact=False), registry=registry, mlflow_client=None, workdir=tmp_path
            )

    def test_an_artifact_changed_after_registration_is_refused(self, registry, tmp_path):
        mv = _register(registry, tmp_path)
        registry.promote_model("clf", mv.version, ModelStage.PRODUCTION)
        stored = Path(registry.storage.base_path) / mv.artifact_uri
        stored.write_bytes(stored.read_bytes() + b"tampered")
        with pytest.raises(ServingError, match="does not match the one recorded"):
            prepare_model(_ref(), registry=registry, mlflow_client=None, workdir=tmp_path)

    def test_evidence_names_the_exact_model(self, registry, tmp_path):
        mv = _register(registry, tmp_path)
        registry.promote_model("clf", mv.version, ModelStage.PRODUCTION)
        served = prepare_model(_ref(), registry=registry, mlflow_client=None, workdir=tmp_path)
        assert served.evidence() == {
            "source": "ducta",
            "name": "clf",
            "version": 1,
            "stage_at_resolution": "production",
            "uri": mv.artifact_uri,
            "framework": "sklearn",
            "artifact_sha256": mv.artifact_sha256,
            "hash_source": "registry",
        }


class TestTheCachePinsOneVersionPerRun:
    def test_a_promotion_mid_run_does_not_change_the_model(self, registry, tmp_path):
        v1 = _register(registry, tmp_path, c=1.0)
        registry.promote_model("clf", v1.version, ModelStage.PRODUCTION)
        cache = ModelCache(lambda: registry, lambda: None)

        first = cache.get(_ref().model_dump())
        v2 = _register(registry, tmp_path, c=2.0)
        registry.promote_model("clf", v2.version, ModelStage.PRODUCTION)
        second = cache.get(_ref().model_dump())

        assert first.resolved.version == second.resolved.version == 1

    def test_other_scoring_options_share_the_loaded_model(self, registry, tmp_path):
        v1 = _register(registry, tmp_path)
        registry.promote_model("clf", v1.version, ModelStage.PRODUCTION)
        cache = ModelCache(lambda: registry, lambda: None)
        a = cache.get(_ref())
        b = cache.get(_ref(output_col="p", method="predict_proba"))
        assert a.model is b.model and b.ref.output_col == "p"


class TestAReproductionServesThePinnedVersion:
    """Reproduced after a promotion, a scoring run scored with today's production model."""

    def test_the_pin_wins_over_the_stage(self, registry, tmp_path):
        v1 = _register(registry, tmp_path, c=1.0)
        registry.promote_model("clf", v1.version, ModelStage.PRODUCTION)
        v2 = _register(registry, tmp_path, c=2.0)
        registry.promote_model("clf", v2.version, ModelStage.PRODUCTION)

        pinned = ModelCache(lambda: registry, lambda: None, pins={"clf": 1})
        assert pinned.get(_ref()).resolved.version == 1
        assert ModelCache(lambda: registry, lambda: None).get(_ref()).resolved.version == 2

    def test_an_exact_version_is_left_as_written(self):
        from ducta.mlrun.serving import pinned_ref

        assert pinned_ref(_ref(stage=None, version=2), {"clf": 1}).version == 2
        assert pinned_ref(_ref(), {"other": 1}).stage == "production"

    def test_a_redirected_run_reads_the_real_registry(self, registry, tmp_path):
        from types import SimpleNamespace

        from ducta.mlrun.serving import serving_registry

        v1 = _register(registry, tmp_path)
        registry.promote_model("clf", v1.version, ModelStage.PRODUCTION)
        context = SimpleNamespace(
            execution_mode="local",
            global_config={"mlops_path": str(tmp_path / "scratch" / "mlops")},
            serving_mlops_path=str(tmp_path / "mlops"),
            output_path=str(tmp_path / "scratch"),
        )
        found = serving_registry(context).get_model_by_stage("clf", ModelStage.PRODUCTION)
        assert found.version == 1


class TestScoring:
    @pytest.fixture
    def served(self, registry, tmp_path):
        mv = _register(registry, tmp_path)
        registry.promote_model("clf", mv.version, ModelStage.PRODUCTION)

        def _make(**kw):
            return prepare_model(
                _ref(**kw), registry=registry, mlflow_client=None, workdir=tmp_path
            )

        return _make

    def test_predict_adds_the_output_column(self, served):
        out = score(_frame(), served())
        assert list(out.columns) == ["x", "y", "prediction"]
        assert out["prediction"].tolist() == _frame()["y"].tolist()

    def test_predict_proba_keeps_the_positive_class(self, served):
        out = score(_frame(), served(method="predict_proba", output_col="p"))
        assert out["p"].between(0, 1).all()
        assert out["p"].iloc[-1] > 0.5 > out["p"].iloc[0]

    def test_a_missing_feature_column_is_named(self, served):
        with pytest.raises(ServingError, match=r"missing the model's feature columns: \['x'\]"):
            score(pd.DataFrame({"z": [1.0]}), served())

    def test_a_method_the_model_lacks_lists_the_ones_it_has(self, served):
        with pytest.raises(ServingError, match="no score_samples.*predict, predict_proba"):
            score(_frame(), served(method="score_samples"))

    def test_features_default_to_the_registered_input_schema(self, registry, tmp_path):
        mv = _register(registry, tmp_path, name="noschema", input_schema={})
        registry.promote_model("noschema", mv.version, ModelStage.PRODUCTION)
        served = prepare_model(
            _ref(name="noschema"), registry=registry, mlflow_client=None, workdir=tmp_path
        )
        with pytest.raises(ServingError, match="list its columns in model.features"):
            score(_frame(), served)

    def test_the_builtin_function_reads_one_input(self, served):
        ctx = {"model_ref": served()}
        assert "prediction" in predict(_frame(), ml_context=ctx).columns
        with pytest.raises(ServingError, match="exactly one input, got 2"):
            predict(_frame(), _frame(), ml_context=ctx)


class TestMLflowSource:
    def test_an_alias_is_pinned_and_scored(self, tmp_path, monkeypatch):
        mlflow = pytest.importorskip("mlflow")
        from sklearn.linear_model import LogisticRegression

        from ducta.mlrun.serving import mlflow_client_from_context

        # With a database store MLflow puts artifacts under the working directory.
        monkeypatch.chdir(tmp_path)
        uri = f"sqlite:///{tmp_path / 'mlflow.db'}"

        class _Ctx:
            global_config = {"mlflow": {"tracking_uri": uri}}

        client = mlflow_client_from_context(_Ctx())
        df = _frame()
        with mlflow.start_run():
            mlflow.sklearn.log_model(
                LogisticRegression().fit(df[["x"]], df["y"]),
                name="model",
                registered_model_name="clf",
                input_example=df[["x"]].head(2),
            )
        client.set_registered_model_alias("clf", "champion", "1")

        ref = ModelRef.model_validate(
            {"source": "mlflow", "uri": "models:/clf@champion", "features": ["x"]}
        )
        served = prepare_model(ref, registry=None, mlflow_client=client, workdir=tmp_path / "w")

        assert served.evidence()["uri"] == "models:/clf/1"
        assert served.evidence()["stage_at_resolution"] == "@champion"
        assert served.artifact_sha256.startswith("sha256:")
        assert score(df, served)["prediction"].tolist() == df["y"].tolist()

    def test_a_stage_name_in_the_uri_is_explained(self):
        class _Client:
            pass

        ref = ModelRef.model_validate({"source": "mlflow", "uri": "models:/clf/Production"})
        with pytest.raises(ServingError, match="no longer resolves stages"):
            resolve_model(ref, mlflow_client=_Client())


class TestWhenArrowScoringIsUsed:
    """mapInPandas needs Arrow; Spark 3.x's Arrow cannot run on Java 21+."""

    def _df(self, java, spark_version):
        from types import SimpleNamespace

        if java is None:  # Spark Connect: no local JVM handle

            class _NoJVM:
                @property
                def _jvm(self):
                    raise AttributeError("no JVM")

            sc = _NoJVM()
        else:
            system = SimpleNamespace(getProperty=lambda _key: java)
            sc = SimpleNamespace(
                _jvm=SimpleNamespace(java=SimpleNamespace(lang=SimpleNamespace(System=system)))
            )
        return SimpleNamespace(sparkSession=SimpleNamespace(sparkContext=sc, version=spark_version))

    @pytest.mark.parametrize(
        "java, spark, arrow",
        [
            ("1.8", "3.5.1", True),
            ("17", "3.5.1", True),
            ("21", "3.5.9", False),
            ("21", "4.0.0", True),
            (None, "3.5.1", True),
        ],
    )
    def test_arrow_only_where_it_runs(self, java, spark, arrow):
        from ducta.mlrun.serving import _arrow_udfs_work

        assert _arrow_udfs_work(self._df(java, spark)) is arrow


def test_a_joblib_sklearn_model_registers_with_validation(tmp_path):
    """Regression: the sklearn validator used pickle.load, which cannot read joblib."""
    from sklearn.linear_model import LogisticRegression

    storage = LocalStorageBackend(base_path=str(tmp_path / "mlops"), enable_circuit_breaker=False)
    validating = ModelRegistry(storage=storage, registry_path="model_registry")
    path = tmp_path / "m.joblib"
    joblib.dump(LogisticRegression().fit(_frame()[["x"]], _frame()["y"]), path)

    mv = validating.register_model(
        name="clf",
        artifact_path=str(path),
        artifact_type="sklearn",
        framework="sklearn",
        trust_artifact_source=True,
    )
    assert mv.version == 1


class TestNativeXgboostNeedsNoTrust:
    """A model persisted with ``native=True`` is a ``.json`` booster: loading it executes
    nothing, so a node scores it with ``trust_artifact`` left at its default (false)."""

    def test_register_then_score_without_trust_artifact(self, registry, tmp_path):
        xgb = pytest.importorskip("xgboost")
        from types import SimpleNamespace

        from ducta.mlrun.persistence import persist_model

        df = _frame()
        model = xgb.XGBClassifier(n_estimators=5).fit(df[["x"]], df["y"])
        context = SimpleNamespace(
            mlops_context=SimpleNamespace(model_registry=registry),
            mlops_run_id="run1",
            model_version=None,
        )

        out = persist_model(
            model, context, "native_clf", framework="xgboost", X=df[["x"]], native=True
        )
        registry.promote_model("native_clf", out["version"], ModelStage.PRODUCTION)

        served = prepare_model(
            _ref(name="native_clf", trust_artifact=False),
            registry=registry,
            mlflow_client=None,
            workdir=tmp_path,
        )
        scored = score(df, served)
        assert served.model.__class__.__name__ == "Booster"
        assert scored["prediction"].between(0, 1).all()
        assert scored["prediction"].iloc[-1] > 0.5 > scored["prediction"].iloc[0]


class TestFrameworkVersions:
    """A model served under other library versions than it was registered with says so.

    Seen 2026-11-06: a pickle from scikit-learn 1.9.0 loaded on 1.9.1 only raised an
    InconsistentVersionWarning, which a run log does not show.
    """

    def test_registration_records_them_and_they_survive_a_reread(self, registry, tmp_path):
        mv = _register(registry, tmp_path)
        recorded = registry.get_model_version("clf", mv.version).metadata.framework_versions
        assert recorded["scikit-learn"] == sklearn.__version__ and "python" in recorded

    def test_the_same_versions_say_nothing(self, registry, tmp_path):
        from ducta.mlrun.serving import framework_drift

        mv = _register(registry, tmp_path)
        resolved = resolve_model(_ref(stage=None, version=mv.version), registry=registry)
        assert resolved.framework_versions and framework_drift(resolved) == []

    def test_another_version_is_named(self, registry, tmp_path):
        from dataclasses import replace

        from ducta.mlrun.serving import framework_drift

        mv = _register(registry, tmp_path)
        resolved = resolve_model(_ref(stage=None, version=mv.version), registry=registry)
        minor = replace(resolved, framework_versions={"scikit-learn": "1.0.0"})
        [said] = framework_drift(minor)
        assert "scikit-learn 1.0.0" in said and sklearn.__version__ in said
        major = replace(resolved, framework_versions={"scikit-learn": "0.24.2"})
        assert "another major version" in framework_drift(major)[0]

    def test_a_missing_package_and_python_patch_releases(self, registry, tmp_path):
        import platform
        from dataclasses import replace

        from ducta.mlrun.serving import framework_drift

        mv = _register(registry, tmp_path)
        resolved = resolve_model(_ref(stage=None, version=mv.version), registry=registry)
        major, minor, _ = platform.python_version().split(".")
        same_minor = replace(
            resolved,
            framework_versions={"python": f"{major}.{minor}.0", "not-a-real-dist": "1.0"},
        )
        [said] = framework_drift(same_minor)
        assert "not-a-real-dist 1.0, which is not installed" in said

    def test_a_model_registered_before_this_says_nothing(self, registry, tmp_path):
        from dataclasses import replace

        from ducta.mlrun.serving import framework_drift

        mv = _register(registry, tmp_path)
        resolved = resolve_model(_ref(stage=None, version=mv.version), registry=registry)
        assert framework_drift(replace(resolved, framework_versions={})) == []


class TestSupportLibraryVersions:
    """numpy and pandas sit under every pickle: recorded always, named on a major change only."""

    def test_numpy_and_pandas_are_recorded(self):
        import numpy
        import pandas

        from ducta.mlrun.model_registry import framework_versions

        found = framework_versions("sklearn")
        assert found["numpy"] == numpy.__version__ and found["pandas"] == pandas.__version__
        assert "numpy" in framework_versions("xgboost")

    def test_only_another_major_version_is_named(self, registry, tmp_path):
        from dataclasses import replace

        import numpy

        from ducta.mlrun.serving import framework_drift

        mv = _register(registry, tmp_path)
        resolved = resolve_model(_ref(stage=None, version=mv.version), registry=registry)
        major = int(numpy.__version__.split(".")[0])
        same_major = replace(resolved, framework_versions={"numpy": f"{major}.0.0"})
        assert framework_drift(same_major) == []
        other_major = replace(resolved, framework_versions={"numpy": f"{major - 1}.26.4"})
        [said] = framework_drift(other_major)
        assert "numpy" in said and "another major version" in said


class TestSparkMlClassComesFromPysparkMl:
    """The class a saved Spark ML model names is imported: only pyspark.ml may provide it."""

    @staticmethod
    def _with_metadata(monkeypatch, jvm_class):
        import json
        from types import SimpleNamespace

        pytest.importorskip("pyspark", minversion="3.5")
        from pyspark.sql import SparkSession

        first = json.dumps({"class": jvm_class})
        context = SimpleNamespace(textFile=lambda path: SimpleNamespace(first=lambda: first))
        monkeypatch.setattr(
            SparkSession,
            "getActiveSession",
            staticmethod(lambda: SimpleNamespace(sparkContext=context)),
        )

    @pytest.mark.parametrize(
        "jvm_class", ["org.apache.spark.mlx.Evil", "pyspark.mlevil.Model", "os.system"]
    )
    def test_a_class_outside_pyspark_ml_is_refused(self, monkeypatch, jvm_class):
        from ducta.mlrun.serving import ServingError, _load_spark_ml

        self._with_metadata(monkeypatch, jvm_class)
        with pytest.raises(ServingError, match="is not a Spark ML model class"):
            _load_spark_ml("/models/m")
