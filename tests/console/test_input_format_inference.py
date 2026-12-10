"""Input formats are inferred from the file when none is given."""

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
