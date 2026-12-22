"""``ducta quality report | score`` on every answer the service can give, and its failures.

test_quality_cli.py drives the loop end to end; these pin what each command prints and
exits with when the stored reports are missing, listed, unreadable or blocked.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ducta.check.service import QualityService
from ducta.console.commands.quality_cmds import QualityCommands, _resolve_storage_from_env
from ducta.console.core import ExitCode


def _args(**kw):
    base = {"dataset": "orders", "workspace": ".", "run_id": None, "env": None}
    return SimpleNamespace(**{**base, **kw})


def _service(monkeypatch, name, answer):
    def call(**_kw):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(QualityService, name, staticmethod(call))


def test_an_unknown_subcommand_is_a_general_error():
    assert QualityCommands.handle(_args(quality_command="nope")) == ExitCode.GENERAL_ERROR.value


def test_without_env_no_project_storage_is_resolved():
    assert _resolve_storage_from_env(_args()) is None


class TestReport:
    def test_no_reports_is_a_warning_not_a_failure(self, monkeypatch):
        _service(monkeypatch, "get_report", {"status": "no_reports", "message": "none yet"})
        assert QualityCommands._report(_args()) == ExitCode.SUCCESS.value

    def test_all_reports_lists_their_run_ids(self, monkeypatch, capsys):
        _service(monkeypatch, "get_report", {"status": "list", "run_ids": ["r1", "r2"]})
        assert QualityCommands._report(_args(all_reports=True)) == ExitCode.SUCCESS.value
        assert capsys.readouterr().out.splitlines() == ["Reports for 'orders':", "  r1", "  r2"]

    def test_a_report_as_json(self, monkeypatch, capsys):
        report = {"passed": False, "results": [{"check_name": "row_count", "passed": False}]}
        _service(monkeypatch, "get_report", report)
        code = QualityCommands._report(_args(output_format="json"))
        assert code == ExitCode.SUCCESS.value
        assert json.loads(capsys.readouterr().out) == report

    def test_a_report_as_a_table(self, monkeypatch, capsys):
        report = {"passed": True, "results": [{"check_name": "row_count", "passed": True}]}
        _service(monkeypatch, "get_report", report)
        assert QualityCommands._report(_args(output_format="rich")) == ExitCode.SUCCESS.value
        assert "row_count" in capsys.readouterr().err  # the rich console writes to stderr

    @pytest.mark.parametrize("error", [FileNotFoundError("no such run"), ValueError("corrupt")])
    def test_an_unreadable_report_is_a_general_error(self, monkeypatch, error):
        _service(monkeypatch, "get_report", error)
        assert QualityCommands._report(_args(run_id="r9")) == ExitCode.GENERAL_ERROR.value


class TestScore:
    SCORE = {
        "health_index": 0.62,
        "sanity_score": 1.0,
        "dq_score": None,
        "nodes_blocked": ["clean"],
        "gate_actions": {"load": "pass", "clean": "block"},
    }

    def test_score_as_json(self, monkeypatch, capsys):
        _service(monkeypatch, "get_score", self.SCORE)
        code = QualityCommands.handle(
            _args(quality_command="score", run_id="r1", output_format="json")
        )
        assert code == ExitCode.SUCCESS.value
        assert json.loads(capsys.readouterr().out) == self.SCORE

    def test_score_as_text_names_the_blocked_nodes_and_gate_actions(self, monkeypatch, capsys):
        _service(monkeypatch, "get_score", self.SCORE)
        assert QualityCommands._pipeline_score(_args(run_id="r1")) == ExitCode.SUCCESS.value
        out = capsys.readouterr().err  # the rich console writes to stderr
        assert "Health Index: 0.6200" in out
        assert "dq=—" in out  # a phase that did not run is not a zero
        assert "Blocked nodes: clean" in out
        assert "block" in out

    @pytest.mark.parametrize("error", [FileNotFoundError("no run r1"), KeyError("score")])
    def test_an_unknown_or_broken_run_is_a_general_error(self, monkeypatch, error):
        _service(monkeypatch, "get_score", error)
        assert QualityCommands._pipeline_score(_args(run_id="r1")) == ExitCode.GENERAL_ERROR.value


class TestReportFindsTheDatasetOrItsNode:
    """UX/DX review 2026-12-17: `quality report --dataset silver.etl.clean_data -e dev`
    found nothing: reports are stored under the node that checked the data, in its
    pipeline's folder, and `-p` was required."""

    def _context(self):
        from types import SimpleNamespace

        return SimpleNamespace(
            pipelines_config={"etl": {"nodes": ["extract", "transform"]}},
            nodes_config={
                "extract": {"output": ["bronze.raw"]},
                "transform": {"input": ["bronze.raw"], "output": ["silver.clean"]},
            },
        )

    def test_a_dataset_name_leads_to_the_node_that_wrote_it(self):
        from ducta.console.commands.quality_cmds import _report_candidates

        pairs = _report_candidates(self._context(), "silver.clean", None)

        assert ("transform", "etl") in pairs
        assert pairs[0] == ("silver.clean", "etl")

    def test_a_pipeline_narrows_the_search(self):
        from ducta.console.commands.quality_cmds import _report_candidates

        assert _report_candidates(self._context(), "transform", "etl") == [("transform", "etl")]


def test_reading_reports_creates_no_folders(tmp_path):
    """A read used to leave `quality/_adhoc/<dataset>/` behind in the project's data."""
    from ducta.check.storage import FileStorageBackend

    storage = FileStorageBackend(str(tmp_path))
    assert storage.list_reports("silver.clean", "etl") == []
    assert storage.list_reports_by_recency("silver.clean", "etl") == []
    assert storage.load_report("r1", "silver.clean", "etl") is None
    assert storage.load_baseline("silver.clean", "etl") is None
    assert not storage.delete_report("r1", "silver.clean", "etl")
    assert list(tmp_path.rglob("*")) == []
