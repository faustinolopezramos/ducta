"""A registry operation that fails part-way leaves the registry as it was.

The index is what the stage lookups read, so it is written once, last: a promotion used
to leave two Production versions, and a registration its files without a version.
"""

from __future__ import annotations

import pytest

from ducta.mlrun.exceptions import ModelNotFoundError, ModelRegistrationError
from ducta.mlrun.model_registry import ModelRegistry, ModelStage
from ducta.mlrun.storage import LocalStorageBackend


@pytest.fixture
def registry(tmp_path):
    storage = LocalStorageBackend(base_path=str(tmp_path / "mlops"), enable_circuit_breaker=False)
    return ModelRegistry(storage=storage, registry_path="model_registry", validate_artifacts=False)


def _register(registry, tmp_path):
    artifact = tmp_path / "model.bin"
    artifact.write_bytes(b"weights")
    return registry.register_model(
        name="churn", artifact_path=str(artifact), artifact_type="sklearn", framework="scikit-learn"
    )


def _stages(registry):
    """``(from the metadata files, from the index)``, by version."""
    index = registry._load_models_index()
    from_index = {int(r["version"]): r["stage"] for _, r in index.iterrows()}
    from_files = {
        v: registry.get_model_version("churn", v).metadata.stage.value for v in from_index
    }
    return from_files, from_index


def _fail_on(monkeypatch, target, name, matches=lambda *a, **k: True):
    original = getattr(target, name)

    def wrapper(*args, **kwargs):
        if matches(*args, **kwargs):
            raise OSError("disk full")
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, wrapper)


def _files(tmp_path, pattern):
    return sorted(p.name for p in (tmp_path / "mlops").rglob(pattern))


@pytest.fixture
def two_versions(registry, tmp_path):
    _register(registry, tmp_path)
    registry.promote_model("churn", 1, ModelStage.PRODUCTION)
    _register(registry, tmp_path)
    return registry


# The writes of a promotion: both versions' metadata files, then the index.
@pytest.mark.parametrize(
    "writer, matches",
    [
        ("write_json", lambda data, path, **k: path.endswith("v2.json")),
        ("write_json", lambda data, path, **k: path.endswith("v1.json")
         and data["metadata"]["stage"] == "Archived"),
        ("write_dataframe", lambda *a, **k: True),
    ],
    ids=["candidate", "demotion", "index"],
)  # fmt: skip
def test_a_failed_promotion_changes_nothing(two_versions, monkeypatch, writer, matches):
    before = _stages(two_versions)
    _fail_on(monkeypatch, two_versions.storage, writer, matches)

    with pytest.raises(Exception, match="disk full"):
        two_versions.promote_model("churn", 2, ModelStage.PRODUCTION)

    monkeypatch.undo()
    assert _stages(two_versions) == before
    assert two_versions.get_model_by_stage("churn", ModelStage.PRODUCTION).version == 1
    events = [e["event"] for e in two_versions.audit_history("churn")]
    assert events.count("PROMOTE") == 1 and "DEMOTE" not in events


def test_a_promotion_writes_the_index_once(two_versions, monkeypatch):
    writes = []
    original = two_versions.storage.write_dataframe
    monkeypatch.setattr(
        two_versions.storage,
        "write_dataframe",
        lambda df, path, **k: writes.append(path) or original(df, path, **k),
    )
    two_versions.promote_model("churn", 2, ModelStage.PRODUCTION)
    assert len(writes) == 1
    assert _stages(two_versions)[1] == {1: "Archived", 2: "Production"}


@pytest.mark.parametrize(
    "writer, matches",
    [
        ("write_json", lambda data, path, **k: path.endswith("v1.json")),
        ("write_json", lambda data, path, **k: path.endswith("version_counters.json")),
        ("write_dataframe", lambda *a, **k: True),
    ],
    ids=["metadata", "counter", "index"],
)
def test_a_failed_registration_leaves_no_version(registry, tmp_path, monkeypatch, writer, matches):
    _fail_on(monkeypatch, registry.storage, writer, matches)

    with pytest.raises(ModelRegistrationError):
        _register(registry, tmp_path)

    monkeypatch.undo()
    assert registry.list_models() == []
    assert _files(tmp_path, "v[0-9]*.json") == []
    assert [p for p in (tmp_path / "mlops").rglob("artifacts/*/v*")] == []
    # The registry still works, and a number is never given twice.
    assert _register(registry, tmp_path).version >= 1


def test_a_deletion_that_cannot_write_the_index_keeps_the_version(two_versions, monkeypatch):
    _fail_on(monkeypatch, two_versions.storage, "write_dataframe")

    with pytest.raises(Exception, match="disk full"):
        two_versions.delete_model_version("churn", 2)

    monkeypatch.undo()
    kept = two_versions.get_model_version("churn", 2)
    assert two_versions.storage.exists(kept.artifact_uri)


def test_a_deletion_still_deletes(two_versions):
    two_versions.delete_model_version("churn", 2)
    with pytest.raises(ModelNotFoundError):
        two_versions.get_model_version("churn", 2)
