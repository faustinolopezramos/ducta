"""Findings of the module review of 2026-12-08, each pinned by its own test.

* ``ducta stream run`` on a batch pipeline ran it whole (every layer written, a success
  certificate), then failed with "started no queries"; ``stream plan`` printed six
  errors that had nothing to do with the pipeline.
* The ML templates kept one model registry for every environment: prod listed, and could
  promote, the model trained in dev.
* The execution summary counted completed nodes only and left skipped ones out.
* A failed warning check suggested ``fail_fast``, which would not have changed anything.
* ``ducta profile`` / ``quality run`` read a ``.csv`` as parquet without ``--format``.
"""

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


# ── 1. stream commands take streaming and hybrid pipelines only ──────────────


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


# ── 2. one model registry per environment, staging and prod shared ───────────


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


# ── 3. the summary counts and lists every node with an outcome ───────────────


def test_the_summary_lists_a_skipped_node():
    state = ThreadSafeExecutionState(["extract", "transform", "load"], {})
    state.mark_completed("extract", {"status": "success", "start_time": 1.0, "end_time": 2.0})
    state.mark_gate_blocked(
        "transform", {"status": "gate_blocked", "start_time": 2.0, "end_time": 3.0}
    )
    state.mark_skipped("load", "upstream quality gate blocked at 'transform'")
    coordinator = ParallelCoordinator.__new__(ParallelCoordinator)
    coordinator.context = SimpleNamespace(_output_fingerprints={})
    rows = coordinator._summary_rows(state)
    assert [(name, status) for name, status, _, _ in rows] == [
        ("extract", "success"),
        ("transform", "gate_blocked"),
        ("load", "skipped"),
    ]


# ── 4. the data-quality warning says what failed ─────────────────────────────


class _Ctx:
    nodes_config: dict = {}

    def __init__(self, out: str) -> None:
        self.global_config = {"output_path": out}


def _warnings(tmp_path, dq) -> str:
    from loguru import logger

    messages = []
    logger.enable("ducta")  # a library: Ducta's logging is off until a CLI turns it on
    sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
    try:
        QualityCheckExecutor(_Ctx(str(tmp_path))).run_dq_checks(
            pd.DataFrame({"id": [1, 2, 3]}), {"data_quality": dq}, "n"
        )
    finally:
        logger.remove(sink)
        logger.disable("ducta")
    return "".join(messages)


def test_a_failed_warning_check_does_not_suggest_fail_fast(tmp_path):
    text = _warnings(tmp_path, {"checks": {"row_count": {"min": 1000, "severity": "warning"}}})
    assert "warning severity only" in text and "fail_fast" not in text


def test_errors_a_gate_lets_through_are_named(tmp_path):
    text = _warnings(
        tmp_path,
        {
            "checks": {"row_count": {"min": 1000}},
            "quality_gate": {"max_errors": 0, "behavior": "warn_only"},
        },
    )
    assert "the quality gate lets through" in text and "fail_fast" not in text


# ── 5. profile / quality run deduce the format ───────────────────────────────


@pytest.mark.parametrize(
    "path, explicit, expected",
    [
        ("data/input.csv", None, "csv"),
        ("x.JSON", None, "json"),
        ("x.pq", None, "parquet"),
        ("data/table", None, "parquet"),  # a parquet directory
        ("x.csv", "json", "json"),  # --format wins
    ],
)
def test_input_format(path, explicit, expected):
    assert input_file_format(path, explicit) == expected


def test_the_parser_leaves_format_unset():
    parser = UnifiedArgumentParser.create()
    assert parser.parse_args(["profile", "-i", "x.csv"]).format is None
    assert parser.parse_args(["quality", "run", "-i", "x.csv", "-c", "c.yaml"]).format is None


def test_profile_reads_a_csv_without_format(tmp_path, capsys):
    from ducta.console.commands.profile_cmds import ProfileCommands

    data = tmp_path / "orders.csv"
    pd.DataFrame({"id": [1, 2, 3], "amount": [1.0, 2.5, 3.0]}).to_csv(data, index=False)
    args = UnifiedArgumentParser.create().parse_args(["profile", "-i", str(data)])
    assert ProfileCommands.handle(args) == ExitCode.SUCCESS.value
    assert "amount" in capsys.readouterr().out


def test_quality_run_reads_a_csv_without_format(tmp_path, monkeypatch):
    from ducta.console.commands.quality_cmds import QualityCommands

    data = tmp_path / "orders.csv"
    pd.DataFrame({"id": [1, 2, 3]}).to_csv(data, index=False)
    checks = tmp_path / "checks.yaml"
    checks.write_text(yaml.safe_dump({"checks": {"row_count": {"min": 1}}}))
    args = UnifiedArgumentParser.create().parse_args(
        ["quality", "run", "-i", str(data), "-c", str(checks)]
    )
    monkeypatch.chdir(tmp_path)  # its ad-hoc report goes under the working folder
    assert QualityCommands._run(args) == ExitCode.SUCCESS.value
