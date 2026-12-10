"""Model GC: `settings.mlops.gc` loads, and versions pinned by nodes are kept."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from ducta.mlrun.gc import ModelGarbageCollector, pinned_versions
from ducta.mlrun.model_registry import ModelRegistry
from ducta.mlrun.split import SplitError, kfold_splits, split_dataframe
from ducta.mlrun.storage import LocalStorageBackend
from ducta.setting.project.loader import ProjectConfigError, validate_project


def _project(tmp_path: Path, mlops: str) -> Path:
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "ducta.yaml").write_text(
        "version: 2\nproject: p\npaths: {input: d, output: o}\nsettings:\n" f"  mlops: {mlops}\n"
    )
    (tmp_path / "catalog.yaml").write_text("raw: {format: csv, path: x.csv}\n")
    return tmp_path


def test_settings_mlops_gc_loads(tmp_path):
    validate_project(
        _project(tmp_path, "{gc: {max_versions_per_model: 3, model_retention_days: 30}}")
    )


@pytest.mark.parametrize(
    "gc, message",
    [
        ("{max_versionz: 3}", "max_versionz"),
        ("{max_versions_per_model: 0}", "greater than or equal to 1"),
    ],
)
def test_a_wrong_gc_setting_is_an_error(tmp_path, gc, message):
    with pytest.raises(ProjectConfigError) as e:
        validate_project(_project(tmp_path, f"{{gc: {gc}}}"))
    assert message in " | ".join(e.value.problems)


@pytest.fixture
def registry(tmp_path):
    storage = LocalStorageBackend(base_path=str(tmp_path / "mlops"), enable_circuit_breaker=False)
    return ModelRegistry(storage=storage, registry_path="model_registry", validate_artifacts=False)


def _register(registry, tmp_path, content: bytes):
    artifact = tmp_path / f"artifact_{content.decode()}.bin"
    artifact.write_bytes(content)
    return registry.register_model(
        name="churn",
        artifact_path=str(artifact),
        artifact_type="model",
        framework="sklearn",
        metrics={"f1": 0.9},
    )


def test_pinned_versions_reads_the_nodes_that_name_a_version():
    nodes = {
        "score": {"model": {"name": "churn", "version": 1}},
        "score_prod": {"model": {"name": "churn", "stage": "production"}},
        "score_mlflow": {"model": {"source": "mlflow", "uri": "models:/churn/1"}},
        "bad": {"model": {"name": "churn", "version": "x"}},
        "etl": {"run": "x:y"},
    }
    assert pinned_versions(nodes) == {("churn", 1): ["score"]}
    assert pinned_versions(None) == {}


@pytest.mark.parametrize("dry_run", [True, False])
def test_gc_keeps_a_pinned_version(registry, tmp_path, dry_run):
    for content in (b"v1", b"v2", b"v3"):
        _register(registry, tmp_path, content)
    stats = ModelGarbageCollector(
        storage_path=str(tmp_path / "mlops"),
        max_versions_per_model=1,
        pinned={("churn", 1): ["score"]},
    ).run(dry_run=dry_run)

    assert [v["version"] for v in stats["versions"]] == [2]
    assert stats["kept_pinned"] == [{"name": "churn", "version": 1, "nodes": ["score"]}]
    remaining = {int(v["version"]) for v in registry.list_model_versions_lite("churn")}
    assert remaining == ({1, 2, 3} if dry_run else {1, 3})


def test_model_gc_cli_applies_the_project_settings_and_pins(monkeypatch, tmp_path, capsys):
    from ducta.console import mlops_commands
    from ducta.mlrun import gc as gc_module

    seen = {}

    class FakeGC:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def run(self, dry_run=False):
            return {"kept_pinned": [{"name": "churn", "version": 1, "nodes": ["score"]}]}

    monkeypatch.setattr(gc_module, "ModelGarbageCollector", FakeGC)
    monkeypatch.setattr(
        mlops_commands,
        "_project_mlops_settings",
        lambda env: {"gc": {"max_versions_per_model": 2, "model_retention_days": 7}},
    )
    monkeypatch.setattr(
        mlops_commands, "_pinned_model_versions", lambda env: {("churn", 1): ["score"]}
    )
    monkeypatch.setattr(mlops_commands, "_certificate_dir", lambda env: None)

    assert mlops_commands.model_gc(str(tmp_path), dry_run=True) == 0
    assert seen["max_versions_per_model"] == 2 and seen["model_retention_days"] == 7
    assert seen["pinned"] == {("churn", 1): ["score"]}
    assert "Kept (pinned by a pipeline): churn v1 (score)" in capsys.readouterr().out


def test_a_missing_pinned_version_does_not_talk_about_stages(registry):
    from ducta.mlrun.serving import ServingError, resolve_model
    from ducta.setting.project.schema import ModelRef

    with pytest.raises(ServingError) as e:
        resolve_model(ModelRef(name="churn", version=7), registry=registry)
    text = str(e.value)
    assert "no version 7" in text and "model gc" in text and "promote" not in text
