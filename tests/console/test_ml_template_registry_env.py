"""ML templates keep one model registry per environment."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from ducta.console import execution
from ducta.console.commands.profile_cmds import input_file_format
from ducta.console.core import ExitCode
from ducta.console.parser import UnifiedArgumentParser
from ducta.core.errors import ConfigurationError, PipelineNotFoundError
from ducta.core.execution.coordinator import ParallelCoordinator
from ducta.core.execution.quality import QualityCheckExecutor
from ducta.core.execution.state import ThreadSafeExecutionState
from ducta.core.executors.streaming_control import require_streaming_pipeline


def _project(tmp_path, monkeypatch, template) -> Path:
    from ducta.console.templates import TemplateGenerator

    root = tmp_path / "proj"
    TemplateGenerator(root).generate_project(template, "proj")
    monkeypatch.chdir(root)
    monkeypatch.syspath_prepend(str(root))
    return root


@pytest.mark.parametrize("template_name", ["ML_BASIC", "ML_SCORING"])
def test_ml_templates_keep_a_registry_per_environment(tmp_path, monkeypatch, template_name):
    from ducta.console.templates import TemplateType
    from ducta.mlrun.config import StorageBackendFactory
    from ducta.setting.project.loader import load_project_v2

    root = _project(tmp_path, monkeypatch, getattr(TemplateType, template_name))
    paths = {}
    for env in ("dev", "staging", "prod"):
        context = load_project_v2(root, env=env)
        paths[env] = Path(StorageBackendFactory.resolve_mlops_path(context)).as_posix()
    assert paths["dev"].endswith("data/dev/mlops")
    assert paths["staging"] == paths["prod"] and paths["prod"].endswith("data/shared/mlops")
    assert "data/shared/" in (root / ".gitignore").read_text()
    assert "mlops_data" not in (root / "ducta.yaml").read_text()
