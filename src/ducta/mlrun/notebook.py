"""A project's models from a notebook or a script, outside a run.

    import ducta
    from ducta.mlrun import load_model

    model = load_model("churn-model", env="dev", trust=True)      # production's version
    features = ducta.read_dataset("silver.features", env="dev", as_pandas=True)
    model.predict(features.drop(columns=["customer_id", "churned"]))

Both (``read_dataset`` lives in :mod:`ducta.gate.notebook`) find the project as the
CLI does (the current directory, or ``path``) and apply ``env``'s overrides, so they
read what a run in that environment reads: the same registry, the same files.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Optional

from loguru import logger


def _context(path: Optional[Any], env: Optional[str]) -> Any:
    from ducta.setting.project.loader import load_project

    return load_project(path, env)


def load_model(
    name: str,
    *,
    stage: Optional[str] = None,
    version: Optional[int] = None,
    env: Optional[str] = None,
    path: Optional[Any] = None,
    trust: bool = False,
) -> Any:
    """A registered model, ready to call ``predict`` on.

    With neither ``stage`` nor ``version``, the version in production. The artifact is
    checked against the hash recorded when it was registered, as a serving node checks
    it. A pickle/joblib artifact runs code when loaded: pass ``trust=True`` only for
    models your own pipelines registered.
    """
    from ducta.mlrun.config import DEFAULT_REGISTRY_PATH, StorageBackendFactory
    from ducta.mlrun.model_registry import ModelRegistry
    from ducta.mlrun.serving import prepare_model
    from ducta.mlrun.storage import LocalStorageBackend
    from ducta.setting.project.schema import ModelRef

    if stage is not None and version is not None:
        raise ValueError("give stage or version, not both")
    context = _context(path, env)
    mlops_path = StorageBackendFactory.resolve_mlops_path(context)
    if not mlops_path:
        raise ValueError("this project has no MLOps storage: set settings.mlops.path")
    registry = ModelRegistry(
        storage=LocalStorageBackend(base_path=mlops_path), registry_path=DEFAULT_REGISTRY_PATH
    )
    ref = ModelRef(
        name=name,
        version=version,
        stage=None if version is not None else (stage or "production"),
        trust_artifact=trust,
    )
    # Kept for the session: a native artifact (a directory) may be read lazily.
    workdir = Path(tempfile.mkdtemp(prefix="ducta-model-"))
    served = prepare_model(ref, registry=registry, mlflow_client=None, workdir=workdir)
    logger.info("Loaded model '{}' v{} from {}", name, served.resolved.version, mlops_path)
    return served.model
