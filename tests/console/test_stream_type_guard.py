"""Stream commands refuse pipelines that are not streaming or hybrid."""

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


@pytest.mark.parametrize("kind", ["batch", "ml"])
def test_a_non_stream_pipeline_is_refused_by_type(kind):
    context = SimpleNamespace(pipelines_config={"etl": {"type": kind}})
    with pytest.raises(ConfigurationError, match=f"'etl' is a {kind} pipeline.*ducta start -p etl"):
        require_streaming_pipeline(context, "etl")


@pytest.mark.parametrize("kind", ["streaming", "hybrid"])
def test_stream_and_hybrid_pipelines_pass(kind):
    require_streaming_pipeline(SimpleNamespace(pipelines_config={"p": {"type": kind}}), "p")


def test_a_missing_type_means_batch_and_an_unknown_pipeline_is_named():
    with pytest.raises(ConfigurationError, match="batch pipeline"):
        require_streaming_pipeline(SimpleNamespace(pipelines_config={"p": {}}), "p")
    with pytest.raises(PipelineNotFoundError):
        require_streaming_pipeline(SimpleNamespace(pipelines_config={"p": {}}), "q")


def test_stream_run_on_a_batch_pipeline_writes_nothing(tmp_path, monkeypatch):
    from ducta.console.templates import TemplateType

    root = _project(tmp_path, monkeypatch, TemplateType.MEDALLION_BASIC)
    code = execution.run_streaming_pipeline_cli(None, "etl", env="dev")
    assert code == ExitCode.CONFIGURATION_ERROR.value
    # Nothing ran: no layer written, no certificate sealed.
    assert not (root / "data" / "dev").exists()


def test_stream_plan_on_a_batch_pipeline_says_so_once(tmp_path, monkeypatch, capsys):
    from ducta.console.templates import TemplateType

    _project(tmp_path, monkeypatch, TemplateType.MEDALLION_BASIC)
    code = execution.plan_streaming_pipeline_cli(None, "etl", env="dev")
    out = capsys.readouterr()
    assert code == ExitCode.CONFIGURATION_ERROR.value
    assert "is not registered" not in out.out + out.err  # the old, unrelated errors
