"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0
"""

import math
import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

import pandas as pd  # type: ignore
from loguru import logger

from ducta.mlrun.concurrency import file_lock
from ducta.mlrun.exceptions import (
    ArtifactNotFoundError,
    ArtifactValidationError,
    ModelNotFoundError,
    ModelRegistrationError,
    PromotionGateError,
    ProtectedVersionError,
)
from ducta.mlrun.storage import StorageBackend
from ducta.mlrun.validators import (
    ArtifactValidator,
    PathValidator,
    validate_artifact_type,
    validate_description,
    validate_framework,
    validate_metrics,
    validate_model_name,
    validate_parameters,
    validate_tags,
)


class ModelStage(str, Enum):
    """Model lifecycle stage."""

    STAGING = "Staging"
    PRODUCTION = "Production"
    ARCHIVED = "Archived"


@dataclass
class PromotionPolicy:
    """Metric gate a model must pass to be promoted to Production."""

    metric: str
    min_delta: float = 0.0
    compare_to: str = "current_production"  # or "baseline"
    higher_is_better: bool = True
    require_schema_match: bool = False

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PromotionPolicy":
        valid = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in valid})

    @classmethod
    def from_settings(cls, mlops: Any) -> Optional["PromotionPolicy"]:
        """``settings.mlops.promotion_policy`` as a policy; ``None`` when there is none.

        ``ValueError`` when it is set but unusable (not a mapping, no ``metric``, a bad
        value). The one reader for the CLI, the API and the training node, which each
        had their own copy.
        """
        raw = mlops.get("promotion_policy") if isinstance(mlops, dict) else None
        if raw is None:
            return None
        if not isinstance(raw, dict) or not raw.get("metric"):
            raise ValueError("mlops.promotion_policy is set but names no metric")
        try:
            return cls.from_dict(raw)
        except Exception as e:  # noqa: BLE001 — any unusable value is reported the same way
            raise ValueError(f"mlops.promotion_policy is invalid: {e}") from e


@dataclass
class ModelMetadata:
    """Model metadata."""

    name: str
    framework: str
    version: int
    created_at: str
    description: str = ""
    hyperparameters: Dict[str, Any] = field(default_factory=dict)
    metrics: Dict[str, float] = field(default_factory=dict)
    tags: Dict[str, str] = field(default_factory=dict)
    stage: ModelStage = ModelStage.STAGING
    input_schema: Optional[Dict[str, str]] = None
    output_schema: Optional[Dict[str, str]] = None
    dependencies: List[str] = field(default_factory=list)
    #: The versions it was registered with ({"python": "3.13.14", "scikit-learn": "1.9.0"}),
    #: compared with the installed ones when it is served. Empty before Ducta recorded it.
    framework_versions: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        d = asdict(self)
        d["stage"] = self.stage.value
        return d

    def validate_consistency(self, other: "ModelMetadata") -> List[str]:
        """
        Validate consistency against another metadata version.
        Useful for checking schema Drift or incompatible metrics.
        """
        warnings = []

        # Check framework consistency
        if self.framework != other.framework:
            warnings.append(f"Framework mismatch: {self.framework} vs {other.framework}")

        # Check input schema changes
        if self.input_schema != other.input_schema:
            warnings.append("Input schema has changed between versions")

        # Check for missing metrics that were previously present
        missing_metrics = set(other.metrics.keys()) - set(self.metrics.keys())
        if missing_metrics:
            warnings.append(f"Missing previously tracked metrics: {missing_metrics}")

        return warnings

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ModelMetadata":
        """Create from dictionary with safe field filtering."""
        # Get valid field names for this dataclass
        valid_fields = {f.name for f in fields(cls)}

        # Filter only valid fields to avoid TypeError on unknown keys
        filtered_data = {k: v for k, v in data.items() if k in valid_fields}

        # Handle stage enum conversion
        filtered_data["stage"] = ModelStage(filtered_data.get("stage", "Staging"))

        return cls(**filtered_data)


@dataclass
class ModelVersion:
    """Model version information."""

    model_id: str
    version: int
    metadata: ModelMetadata
    artifact_uri: str
    artifact_type: str  # "sklearn", "xgboost", "pytorch", "onnx", etc.
    created_at: str
    updated_at: str
    experiment_run_id: Optional[str] = None
    size_bytes: Optional[int] = None
    # SHA-256 of the artifact as registered; serving refuses a copy that no longer
    # matches. None for versions registered before Ducta recorded it.
    artifact_sha256: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "model_id": self.model_id,
            "version": self.version,
            "metadata": self.metadata.to_dict(),
            "artifact_uri": self.artifact_uri,
            "artifact_type": self.artifact_type,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "experiment_run_id": self.experiment_run_id,
            "size_bytes": self.size_bytes,
            "artifact_sha256": self.artifact_sha256,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ModelVersion":
        """Create from dictionary. Keys this Ducta does not know (written by a newer
        one) are skipped, as :meth:`ModelMetadata.from_dict` does."""
        valid = {f.name for f in fields(cls)}
        kept = {k: v for k, v in data.items() if k in valid}
        kept["metadata"] = ModelMetadata.from_dict(data["metadata"])
        return cls(**kept)


#: The distributions whose version decides whether a model of each framework loads
#: and predicts the same; "python" is always recorded.
FRAMEWORK_DISTRIBUTIONS: Dict[str, tuple] = {
    "sklearn": ("scikit-learn", "joblib"),
    "scikit-learn": ("scikit-learn", "joblib"),
    "pickle": ("scikit-learn", "joblib"),
    "joblib": ("scikit-learn", "joblib"),
    "xgboost": ("xgboost",),
    "lightgbm": ("lightgbm",),
    "catboost": ("catboost",),
    "pytorch": ("torch",),
    "tensorflow": ("tensorflow",),
    "keras": ("keras",),
    "jax": ("jax",),
    "onnx": ("onnx", "onnxruntime"),
    "spark-mllib": ("pyspark",),
    "mlflow_pyfunc": ("mlflow",),
}


#: Under every framework's pickle: a model from numpy 1 does not load on numpy 2.
#: Serving names them only on another major version (:func:`ducta.mlrun.serving.framework_drift`).
SUPPORT_DISTRIBUTIONS: tuple = ("numpy", "pandas")


def framework_versions(framework: str) -> Dict[str, str]:
    """The installed versions that matter for a *framework* model, by distribution."""
    import platform
    from importlib import metadata

    found = {"python": platform.python_version()}
    wanted = FRAMEWORK_DISTRIBUTIONS.get(str(framework).lower(), ()) + SUPPORT_DISTRIBUTIONS
    for distribution in dict.fromkeys(wanted):
        try:
            found[distribution] = metadata.version(distribution)
        except metadata.PackageNotFoundError:
            continue
    return found


class ModelRegistry:
    """
    Model Registry for versioning and managing models.
    """

    _INDEX_FILENAME = "index.parquet"

    def __init__(
        self,
        storage: StorageBackend,
        registry_path: str = "model_registry",
        validate_artifacts: bool = True,
    ):
        """
        Initialize Model Registry.
        """
        self.storage = storage
        self.registry_path = registry_path
        self.validate_artifacts = validate_artifacts
        # Flag to track if structure has been ensured (lazy initialization)
        self._structure_ensured = False
        logger.debug(f"ModelRegistry initialized at {registry_path}")

    def _metadata_path(self, model_id: str, version: int) -> str:
        """Path to a version's metadata JSON: <registry_path>/metadata/<model_id>/v<version>.json."""
        return str(Path(self.registry_path) / "metadata" / model_id / f"v{version}.json")

    @contextmanager
    def _registry_lock(self, timeout: float = 30.0):
        """Context manager for registry write operations"""
        lock_path = str(Path(self.registry_path) / "models.lock")
        base_path = getattr(self.storage, "base_path", None)
        with file_lock(lock_path, timeout=timeout, base_path=base_path):
            yield

    _COUNTERS_FILENAME = "version_counters.json"

    def _counters_path(self) -> str:
        return str(Path(self.registry_path) / "models" / self._COUNTERS_FILENAME)

    def _load_counters(self) -> Dict[str, Dict[str, Any]]:
        """``{name: {"model_id": ..., "last_version": n}}`` — the highest version ever issued.

        The index only knows the versions that still exist. Numbering from it alone hands a
        deleted version's number to the next model, so a pipeline pinned to ``version: 3``,
        an audit entry or a certificate naming v3 would silently point at a different
        artifact. Callers hold the registry lock.
        """
        try:
            data = self.storage.read_json(self._counters_path())
        except FileNotFoundError:
            return {}
        return data if isinstance(data, dict) else {}

    def _save_counter(self, name: str, model_id: str, last_version: int) -> None:
        counters = self._load_counters()
        previous = int(counters.get(name, {}).get("last_version", 0))
        counters[name] = {"model_id": model_id, "last_version": max(previous, last_version)}
        self.storage.write_json(counters, self._counters_path(), mode="overwrite")

    def _ensure_registry_structure(self) -> None:
        """
        Ensure registry directory structure exists (lazy initialization).
        This is only called when actually registering a model.
        """
        if self._structure_ensured:
            return

        base_path = Path(self.registry_path)
        paths = [
            str(base_path / "models"),
            str(base_path / "versions"),
            str(base_path / "artifacts"),
            str(base_path / "metadata"),
        ]
        for path in paths:
            if not self.storage.exists(path):
                # Create empty marker file
                try:
                    self.storage.write_json(
                        {"created": datetime.now(tz=timezone.utc).isoformat()},
                        str(Path(path) / ".registry_marker.json"),
                        mode="overwrite",
                    )
                except Exception:  # noqa: BLE001 — ignored: registry bookkeeping degrades, it does not fail
                    pass

        self._structure_ensured = True
        logger.debug(f"Registry structure ensured at {self.registry_path}")

    def _audit_log(
        self,
        event_type: str,
        model_name: str,
        version: int,
        user: Optional[str] = None,
        reason: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Record an event in the model audit log.
        v2.1+: Provides traceability for regulatory and compliance requirements.
        """
        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event_type,
            "model": model_name,
            "version": version,
            "user": user or os.getenv("USER") or os.getenv("USERNAME") or "unknown",
            "reason": reason or "No reason provided",
            "details": details or {},
        }

        try:
            entry_id = str(uuid4())  # Full 128-bit UUID for collision safety
            self.storage.write_json(
                log_entry,
                str(
                    Path(self.registry_path)
                    / "metadata"
                    / f"audit_{model_name}_{version}_{entry_id}.json"
                ),
            )
        except Exception as e:  # noqa: BLE001 — logged: registry bookkeeping degrades, it does not fail
            logger.warning(f"Could not write audit log: {e}")

    def register_model(
        self,
        name: str,
        artifact_path: str,
        artifact_type: str,
        framework: str,
        description: str = "",
        hyperparameters: Optional[Dict[str, Any]] = None,
        metrics: Optional[Dict[str, float]] = None,
        tags: Optional[Dict[str, str]] = None,
        input_schema: Optional[Dict[str, str]] = None,
        output_schema: Optional[Dict[str, str]] = None,
        dependencies: Optional[List[str]] = None,
        experiment_run_id: Optional[str] = None,
        audit_info: Optional[Dict[str, Optional[str]]] = None,
        trust_artifact_source: bool = False,
    ) -> ModelVersion:
        """
        Register a new model or version with validation and locking.
        """
        self._ensure_registry_structure()

        try:
            # Validate inputs
            name = validate_model_name(name)
            framework = validate_framework(framework)
            artifact_type = validate_artifact_type(artifact_type)
            description = validate_description(description) or ""
            hyperparameters = validate_parameters(hyperparameters)
            tags = validate_tags(tags)
            metrics = validate_metrics(metrics)

            logger.debug(f"Input validation passed for model '{name}'")

        except Exception as e:
            logger.error(f"Validation failed for model registration: {e}")
            raise ModelRegistrationError(name, str(e)) from e

        artifact_file = Path(artifact_path)
        try:
            PathValidator.validate_file_exists(artifact_file)
            PathValidator.validate_is_file_or_dir(artifact_file)
        except Exception as e:
            logger.error(f"Artifact not found: {e}")
            raise ArtifactNotFoundError(artifact_path) from e

        try:
            if self.validate_artifacts:
                ArtifactValidator.validate_artifact(
                    artifact_path=str(artifact_file),
                    framework=framework,
                    trust_artifact_source=trust_artifact_source,
                )
            logger.debug(f"Artifact validation passed: {artifact_file}")

        except Exception as e:
            logger.error(f"Artifact validation failed: {e}")
            raise ArtifactValidationError(artifact_path, framework, str(e)) from e

        try:
            with self._registry_lock():
                model_id = str(uuid4())
                version = 1

                try:
                    models_df = self._load_models_index()
                except Exception:  # noqa: BLE001 — falls back: registry bookkeeping degrades, it does not fail
                    models_df = pd.DataFrame(columns=["model_id", "name", "version", "created_at"])

                counter = self._load_counters().get(name, {})
                last_issued = int(counter.get("last_version", 0))
                if "name" in models_df.columns and name in models_df["name"].values:
                    model_rows = models_df[models_df["name"] == name]
                    last_issued = max(last_issued, int(model_rows["version"].max()))
                    model_id = model_rows["model_id"].iloc[-1]
                elif counter.get("model_id"):
                    # every version was deleted: the name keeps its id and its numbering
                    model_id = str(counter["model_id"])
                version = last_issued + 1
                if version > 1:
                    logger.debug(f"Model '{name}' exists, registering version {version}")
                else:
                    logger.debug(f"Registering new model '{name}' as version 1")

                now = datetime.now(tz=timezone.utc).isoformat()

                metadata = ModelMetadata(
                    name=name,
                    framework=framework,
                    version=version,
                    created_at=now,
                    description=description,
                    hyperparameters=hyperparameters or {},
                    metrics=metrics or {},
                    tags=tags or {},
                    input_schema=input_schema,
                    output_schema=output_schema,
                    dependencies=dependencies or [],
                    framework_versions=framework_versions(framework),
                )

                artifact_destination = str(
                    Path(self.registry_path) / "artifacts" / model_id / f"v{version}"
                )
                metadata_path = self._metadata_path(model_id, version)
                index_before = self._load_models_index()
                try:
                    artifact_metadata = self.storage.write_artifact(
                        str(artifact_file), artifact_destination, mode="overwrite"
                    )
                    from ducta.mlrun.serving import artifact_digest

                    artifact_sha256 = artifact_digest(artifact_file)

                    model_version = ModelVersion(
                        model_id=model_id,
                        version=version,
                        metadata=metadata,
                        artifact_uri=artifact_destination,
                        artifact_type=artifact_type,
                        created_at=now,
                        updated_at=now,
                        experiment_run_id=experiment_run_id,
                        size_bytes=artifact_metadata.size_bytes,
                        artifact_sha256=artifact_sha256,
                    )

                    self.storage.write_json(
                        model_version.to_dict(), metadata_path, mode="overwrite"
                    )
                    self._save_counter(name, model_id, version)
                    # Last: the version exists once the index names it.
                    self._update_models_index(model_version)
                except BaseException:
                    self._restore_index(index_before)
                    self._discard(artifact_destination, metadata_path)
                    raise

                logger.info(
                    f"Registered model '{name}' version {version} "
                    f"(ID: {model_id}, size: {artifact_metadata.size_bytes} bytes)"
                )

                audit_user: Optional[str] = None
                audit_reason: Optional[str] = None
                if audit_info:
                    audit_user = audit_info.get("user")
                    audit_reason = audit_info.get("reason")

                self._audit_log(
                    "REGISTER",
                    name,
                    version,
                    audit_user,
                    audit_reason,
                    {
                        "framework": framework,
                        "artifact_type": artifact_type,
                        "run_id": experiment_run_id,
                    },
                )

                return model_version

        except ArtifactNotFoundError:
            raise
        except Exception as e:
            logger.error(f"Model registration failed: {e}")
            raise ModelRegistrationError(name, str(e)) from e

    def get_model_version(
        self,
        name: str,
        version: Optional[int] = None,
    ) -> ModelVersion:
        """
        Get specific model version.
        """
        models_df = self._load_models_index()
        model_rows = models_df[models_df["name"] == name]

        if model_rows.empty:
            raise ModelNotFoundError(name)

        if version is None:
            model_rows = model_rows.sort_values("version", ascending=False)
            row = model_rows.iloc[0]
        else:
            row = model_rows[model_rows["version"] == version]
            if row.empty:
                raise ModelNotFoundError(name, version)
            row = row.iloc[0]

        metadata_path = self._metadata_path(row["model_id"], row["version"])
        data = self.storage.read_json(metadata_path)
        return ModelVersion.from_dict(data)

    def get_model_by_stage(self, name: str, stage: ModelStage) -> ModelVersion:
        """Get latest model version for a given stage."""
        models_df = self._load_models_index()
        model_rows = models_df[models_df["name"] == name]

        if model_rows.empty:
            raise ModelNotFoundError(name)

        if "stage" in model_rows.columns:
            stage_rows = model_rows[model_rows["stage"] == stage.value]
            if not stage_rows.empty:
                best_row = stage_rows.sort_values("version", ascending=False).iloc[0]
                metadata_path = self._metadata_path(best_row["model_id"], best_row["version"])
                data = self.storage.read_json(metadata_path)
                return ModelVersion.from_dict(data)
            raise ModelNotFoundError(f"{name} in stage {stage.value}")

        candidates: List[ModelVersion] = []
        for _, row in model_rows.iterrows():
            metadata_path = self._metadata_path(row["model_id"], row["version"])
            data = self.storage.read_json(metadata_path)
            mv = ModelVersion.from_dict(data)
            if mv.metadata.stage == stage:
                candidates.append(mv)

        if not candidates:
            raise ModelNotFoundError(f"{name} in stage {stage.value}")

        return sorted(candidates, key=lambda mv: mv.version, reverse=True)[0]

    def list_models(self) -> List[Dict[str, Any]]:
        """List all registered models with latest version."""
        models_df = self._load_models_index()
        if models_df.empty:
            return []

        latest = models_df.sort_values("version", ascending=False).drop_duplicates(
            "name", keep="first"
        )

        result = []
        for _, row in latest.iterrows():
            model_version = self.get_model_version(row["name"], int(row["version"]))
            result.append(
                {
                    "name": row["name"],
                    "model_id": row["model_id"],
                    "latest_version": int(row["version"]),
                    "stage": model_version.metadata.stage.value,
                    "created_at": model_version.created_at,
                    "framework": model_version.metadata.framework,
                }
            )

        return result

    def list_model_versions(self, name: str) -> List[Dict[str, Any]]:
        """List all versions of a model."""
        models_df = self._load_models_index()
        model_rows = models_df[models_df["name"] == name].sort_values("version", ascending=False)

        if model_rows.empty:
            raise ModelNotFoundError(name)

        result = []
        for _, row in model_rows.iterrows():
            model_version = self.get_model_version(name, int(row["version"]))
            result.append(
                {
                    "version": int(row["version"]),
                    "stage": model_version.metadata.stage.value,
                    "created_at": model_version.created_at,
                    "artifact_type": model_version.artifact_type,
                    "framework": model_version.metadata.framework,
                    "metrics": model_version.metadata.metrics,
                    "hyperparameters": model_version.metadata.hyperparameters,
                    # The feature contract a serving node reads its columns from.
                    "features": list(model_version.metadata.input_schema or {}) or None,
                    "artifact_sha256": model_version.artifact_sha256,
                    "size_bytes": model_version.size_bytes,
                    "experiment_run_id": model_version.experiment_run_id,
                }
            )

        return result

    def list_model_versions_lite(self, name: str) -> List[Dict[str, Any]]:
        """Cheap version of ``list_model_versions``: answers from the models
        index alone, with zero per-version JSON reads. Returns ``model_id``,
        ``version``, ``created_at``, ``stage``, ``size_bytes`` — no
        ``metrics`` (that needs the full JSON, which is exactly the cost this
        avoids).
        """
        models_df = self._load_models_index()
        model_rows = models_df[models_df["name"] == name].sort_values("version", ascending=False)

        if model_rows.empty:
            raise ModelNotFoundError(name)

        result = []
        for _, row in model_rows.iterrows():
            raw_size = row["size_bytes"]
            result.append(
                {
                    "model_id": row["model_id"],
                    "version": int(row["version"]),
                    "created_at": row["created_at"],
                    "stage": row["stage"],
                    "size_bytes": None if pd.isna(raw_size) else int(raw_size),
                }
            )

        return result

    def promote_model(
        self,
        name: str,
        version: int,
        stage: ModelStage,
        user: Optional[str] = None,
        reason: Optional[str] = None,
        policy: Optional[PromotionPolicy] = None,
        force: bool = False,
    ) -> ModelVersion:
        """
        Promote model to new stage.
        """
        with self._registry_lock():
            model_version = self.get_model_version(name, version)

            gate_bypassed = False
            if policy is not None and stage == ModelStage.PRODUCTION:
                if force:
                    gate_bypassed = True
                    logger.warning(
                        f"Promotion gate BYPASSED (force=True) for {name} v{version}; "
                        f"recording bypass in audit log"
                    )
                else:
                    try:
                        self._check_promotion_gate(name, model_version, policy)
                    except PromotionGateError as refusal:
                        # Recorded where the history reads it: a refusal otherwise
                        # left a trace only in the certificate of the run that tried.
                        self._audit_log(
                            "PROMOTE_REFUSED",
                            name,
                            version,
                            user,
                            reason,
                            {
                                "target_stage": stage.value,
                                "policy_metric": policy.metric,
                                "refusal": refusal.reason,
                            },
                        )
                        raise

            old_stage = model_version.metadata.stage
            others = (
                self._other_production_versions(name, version)
                if stage == ModelStage.PRODUCTION
                else []
            )
            changed = [*others, model_version]
            originals = [mv.to_dict() for mv in changed]
            index_before = self._load_models_index()

            now = datetime.now(tz=timezone.utc).isoformat()
            for other in others:
                other.metadata.stage = ModelStage.ARCHIVED
                other.updated_at = now
            model_version.metadata.stage = stage
            model_version.updated_at = now

            written = 0
            try:
                for mv in changed:
                    self._write_metadata(mv.to_dict())
                    written += 1
                # One write for all of them: the stage lookups read the index, so they
                # see the promotion and its demotions together or not at all.
                self._update_models_index(*changed)
            except BaseException:
                self._restore_index(index_before)
                # A file whose write failed keeps its old content (writes are atomic).
                for original in originals[:written]:
                    try:
                        self._write_metadata(original)
                    except Exception as e:  # noqa: BLE001 — logged: the first error is the one to raise
                        logger.error(
                            "Could not restore {} v{} after a failed promotion: {}",
                            name,
                            original["version"],
                            e,
                        )
                raise

            demoted_versions: List[int] = []
            for other in others:
                demoted_versions.append(other.version)
                self._audit_log(
                    "DEMOTE",
                    name,
                    other.version,
                    user,
                    f"superseded by v{version} promotion to Production",
                    {
                        "old_stage": ModelStage.PRODUCTION.value,
                        "new_stage": ModelStage.ARCHIVED.value,
                    },
                )
                logger.info(
                    f"Model {name} v{other.version} demoted to Archived "
                    f"(superseded by v{version} promotion)"
                )

            logger.debug(f"Model {name} v{version} promoted to {stage.value}")

            audit_details: Dict[str, Any] = {
                "old_stage": old_stage.value,
                "new_stage": stage.value,
            }
            if gate_bypassed and policy is not None:
                audit_details["gate_bypassed"] = True
                audit_details["policy_metric"] = policy.metric
            if demoted_versions:
                audit_details["demoted_versions"] = demoted_versions
            self._audit_log(
                "PROMOTE",
                name,
                version,
                user,
                reason,
                audit_details,
            )

            return model_version

    def _other_production_versions(self, name: str, keep_version: int) -> List[ModelVersion]:
        """Every Production-staged version of ``name`` other than ``keep_version``."""
        models_df = self._load_models_index()
        if models_df.empty or "stage" not in models_df.columns:
            return []

        rows = models_df[
            (models_df["name"] == name)
            & (models_df["stage"] == ModelStage.PRODUCTION.value)
            & (models_df["version"] != keep_version)
        ]

        found: List[ModelVersion] = []
        for _, row in rows.iterrows():
            try:
                other = self.get_model_version(name, int(row["version"]))
            except ModelNotFoundError:
                continue
            # Otherwise the index was stale relative to the metadata file: nothing to do.
            if other.metadata.stage == ModelStage.PRODUCTION:
                found.append(other)
        return found

    def _write_metadata(self, data: Dict[str, Any]) -> None:
        path = self._metadata_path(data["model_id"], data["version"])
        self.storage.write_json(data, path, mode="overwrite")

    def _restore_index(self, before: pd.DataFrame) -> None:
        """Put the models index back to ``before`` if a failed operation changed it."""
        try:
            if not self._load_models_index().equals(before):
                index_path = str(Path(self.registry_path) / "models" / self._INDEX_FILENAME)
                self.storage.write_dataframe(before, index_path, mode="overwrite")
        except Exception as e:  # noqa: BLE001 — logged: the first error is the one to raise
            logger.error("Could not restore the models index: {}", e)

    def _discard(self, *paths: str) -> None:
        """Delete what a failed registration wrote, best effort."""
        for path in paths:
            try:
                if self.storage.exists(path):
                    self.storage.delete(path)
            except Exception as e:  # noqa: BLE001 — logged: the first error is the one to raise
                logger.warning("Could not remove {} after a failed registration: {}", path, e)

    def _check_schema_consistency(
        self,
        name: str,
        candidate: "ModelVersion",
        current: "ModelVersion",
        policy: PromotionPolicy,
    ) -> None:
        """Compare the candidate's feature contract against the incumbent's."""
        from ducta.mlrun.exceptions import PromotionGateError

        if not candidate.metadata.input_schema and not current.metadata.input_schema:
            return

        warnings = candidate.metadata.validate_consistency(current.metadata)
        if not warnings:
            logger.debug(f"Promotion gate: schema consistent for {name} v{candidate.version}")
            return

        detail = "; ".join(warnings)
        if policy.require_schema_match:
            raise PromotionGateError(
                name,
                candidate.version,
                f"schema/contract differs from current Production v{current.version}: "
                f"{detail}. Set promotion_policy.require_schema_match=false to allow it, "
                f"or promote with force=True (audit-logged).",
            )
        logger.warning(
            f"Promotion gate: {name} v{candidate.version} differs from current Production "
            f"v{current.version}: {detail}. Allowing (require_schema_match=false)."
        )

    def _check_promotion_gate(
        self, name: str, candidate: "ModelVersion", policy: PromotionPolicy
    ) -> None:
        """Validate the candidate against the promotion policy; raise on failure."""
        from ducta.mlrun.baseline import compare_to_baseline
        from ducta.mlrun.exceptions import PromotionGateError

        candidate_metrics = candidate.metadata.metrics or {}
        if policy.metric not in candidate_metrics:
            raise PromotionGateError(
                name,
                candidate.version,
                f"candidate has no '{policy.metric}' metric recorded; "
                "register models with metrics to enable gated promotion",
            )

        try:
            candidate_metric_value = float(candidate_metrics[policy.metric])
        except (TypeError, ValueError) as e:
            raise PromotionGateError(
                name,
                candidate.version,
                f"candidate '{policy.metric}' metric is not numeric "
                f"({candidate_metrics[policy.metric]!r})",
            ) from e
        if not math.isfinite(candidate_metric_value):
            raise PromotionGateError(
                name,
                candidate.version,
                f"candidate '{policy.metric}' is {candidate_metric_value} (not a finite "
                "number) — a diverged or broken training run cannot be compared against "
                "anything, so it is refused rather than silently promoted",
            )

        if policy.compare_to == "baseline":
            from ducta.mlrun.training import short_metric

            # train_with_search records `val_auc`/`test_auc` next to `baseline_auc`:
            # the policy's metric may carry a partition prefix its baseline has not.
            baseline_key = next(
                (
                    key
                    for key in (
                        f"baseline_{policy.metric}",
                        f"baseline_{short_metric(policy.metric)}",
                    )
                    if key in candidate_metrics
                ),
                f"baseline_{policy.metric}",
            )
            if baseline_key not in candidate_metrics:
                raise PromotionGateError(
                    name,
                    candidate.version,
                    f"candidate has no '{baseline_key}' metric recorded; "
                    "compare_to='baseline' requires the training node to log baseline "
                    "metrics alongside model metrics (see ducta.mlrun.baseline."
                    "trivial_baseline_metrics)",
                )
            passes, message = compare_to_baseline(
                candidate_metrics,
                {f"baseline_{policy.metric}": candidate_metrics[baseline_key]},
                policy.metric,
                min_delta=policy.min_delta,
                higher_is_better=policy.higher_is_better,
            )
            if not passes:
                raise PromotionGateError(name, candidate.version, message)
            logger.info(f"Promotion gate (vs baseline) passed for {name}: {message}")
            return

        if policy.compare_to != "current_production":
            raise PromotionGateError(
                name,
                candidate.version,
                f"unknown compare_to '{policy.compare_to}' (valid: current_production, baseline)",
            )

        try:
            current = self.get_model_by_stage(name, ModelStage.PRODUCTION)
        except ModelNotFoundError:
            logger.info(
                f"Promotion gate: no model in Production for '{name}' yet; "
                f"first promotion allowed with '{policy.metric}' present"
            )
            return

        self._check_schema_consistency(name, candidate, current, policy)

        current_metrics = current.metadata.metrics or {}
        if policy.metric not in current_metrics:
            logger.warning(
                f"Promotion gate: current Production model {name} v{current.version} has no "
                f"'{policy.metric}' metric; allowing promotion (cannot compare)"
            )
            return

        candidate_value = candidate_metric_value  # already float + finite-checked above
        try:
            current_value = float(current_metrics[policy.metric])
        except (TypeError, ValueError):
            current_value = float("nan")
        if not math.isfinite(current_value):
            logger.warning(
                f"Promotion gate: current Production model {name} v{current.version} has a "
                f"non-finite '{policy.metric}' ({current_metrics[policy.metric]!r}); allowing "
                f"promotion of the finite candidate (cannot compare)"
            )
            return

        delta = (
            candidate_value - current_value
            if policy.higher_is_better
            else current_value - candidate_value
        )
        if delta < policy.min_delta:
            raise PromotionGateError(
                name,
                candidate.version,
                f"{policy.metric}={candidate_value:.4f} does not beat current Production "
                f"v{current.version} ({policy.metric}={current_value:.4f}) by min_delta="
                f"{policy.min_delta:+.4f} (delta={delta:+.4f})",
            )
        logger.info(
            f"Promotion gate passed for {name} v{candidate.version}: "
            f"{policy.metric} {candidate_value:.4f} vs Production {current_value:.4f} "
            f"(delta={delta:+.4f}, min={policy.min_delta:+.4f})"
        )

    def delete_model_version(
        self,
        name: str,
        version: int,
        force: bool = False,
        user: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> None:
        """Delete specific model version and remove it from the index (audit-logged)."""
        with self._registry_lock():
            model_version = self.get_model_version(name, version)

            if model_version.metadata.stage == ModelStage.PRODUCTION and not force:
                raise ProtectedVersionError(name, version, stage=ModelStage.PRODUCTION.value)

            # Remember the numbering first (registries written before the counter existed
            # learn it here): the number of a deleted version is never issued again.
            index = self._load_models_index()
            issued = index[index["name"] == name]["version"] if not index.empty else []
            self._save_counter(
                name,
                model_version.model_id,
                max([int(v) for v in issued] + [int(version)]),
            )

            # The index first: once it stops naming the version, nobody reads its files.
            # The other order left a listed version without them when this write failed.
            df = self._load_models_index()
            if not df.empty:
                df = df[~((df["name"] == name) & (df["version"] == version))]
                index_path = str(Path(self.registry_path) / "models" / self._INDEX_FILENAME)
                self.storage.write_dataframe(df, index_path, mode="overwrite")

            # Delete artifact
            try:
                self.storage.delete(model_version.artifact_uri)
            except Exception as e:  # noqa: BLE001 — logged: registry bookkeeping degrades, it does not fail
                logger.warning(f"Could not delete artifact: {e}")

            # Delete metadata
            metadata_path = self._metadata_path(model_version.model_id, version)
            try:
                self.storage.delete(metadata_path)
            except Exception as e:  # noqa: BLE001 — logged: registry bookkeeping degrades, it does not fail
                logger.warning(f"Could not delete metadata: {e}")

            # A deletion left no trace: the history showed a version that was simply gone.
            self._audit_log(
                "DELETE",
                name,
                version,
                user,
                reason,
                {"stage": model_version.metadata.stage.value, "forced": bool(force)},
            )

        logger.info(f"Deleted {name} v{version}")

    def audit_history(self, name: str) -> List[Dict[str, Any]]:
        """Every audit entry of model *name*, newest first: registrations, promotions,
        refused promotions, deletions — who, when, why.

        Entries are one JSON file each (``metadata/audit_<name>_<version>_<uuid>.json``);
        the storage interface cannot list files, so only a local registry can answer,
        and any other backend returns ``[]``. Filtered on the entry's own ``model``:
        a name can be the prefix of another one.
        """
        import json

        from ducta.mlrun.storage import LocalStorageBackend

        if not isinstance(self.storage, LocalStorageBackend):
            return []
        folder = self.storage._get_full_path(str(Path(self.registry_path) / "metadata"))
        entries: List[Dict[str, Any]] = []
        for path in folder.glob(f"audit_{name}_*.json"):
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                logger.debug(f"Unreadable audit entry {path.name}: {e}")
                continue
            if isinstance(entry, dict) and entry.get("model") == name:
                entries.append(entry)
        return sorted(entries, key=lambda e: str(e.get("timestamp", "")), reverse=True)

    def check_promotion_gate(
        self, name: str, version: int, policy: PromotionPolicy
    ) -> Optional[str]:
        """Why *policy* would refuse promoting *version* to Production, or None if it
        would pass. Changes nothing: the same check ``promote_model`` runs."""
        try:
            self._check_promotion_gate(name, self.get_model_version(name, version), policy)
        except PromotionGateError as refusal:
            return refusal.reason
        return None

    def _load_models_index(self) -> pd.DataFrame:
        """Load models index."""
        try:
            index_path = str(Path(self.registry_path) / "models" / self._INDEX_FILENAME)
            return self.storage.read_dataframe(index_path)
        except FileNotFoundError:
            return pd.DataFrame(
                columns=["model_id", "name", "version", "created_at", "stage", "size_bytes"]
            )

    def _update_models_index(self, *model_versions: ModelVersion) -> None:
        """Write the rows (with their stage) of *model_versions* into the models index.

        The stage is there so that get_model_by_stage can filter without reading every
        JSON metadata file. Callers hold ``_registry_lock``: every write to the index
        happens under it. (It had a second lock of its own, ``models/.index.lock``,
        that no caller used and that would not have excluded a registration.)
        """
        df = self._load_models_index()

        new_rows = pd.DataFrame(
            [
                {
                    "model_id": mv.model_id,
                    "name": mv.metadata.name,
                    "version": mv.version,
                    "created_at": mv.created_at,
                    "stage": mv.metadata.stage.value,
                    "size_bytes": mv.size_bytes,
                }
                for mv in model_versions
            ]
        )

        df = pd.concat([df, new_rows], ignore_index=True)
        df = df.drop_duplicates(subset=["model_id", "version"], keep="last")

        index_path = str(Path(self.registry_path) / "models" / self._INDEX_FILENAME)
        self.storage.write_dataframe(df, index_path, mode="overwrite")
