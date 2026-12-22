"""A declared data-quality gate decides, as the sanity gate does: with
``behavior: warn_only`` failing checks are reported and the node carries on."""

from __future__ import annotations

import pandas as pd
import pytest

from ducta.check.core import QualityChecksFailed, QualityGateBlocked
from ducta.core.execution.quality import QualityCheckExecutor


class _Ctx:
    nodes_config: dict = {}

    def __init__(self, out: str) -> None:
        self.global_config = {"output_path": out}


@pytest.fixture
def executor(tmp_path) -> QualityCheckExecutor:
    # Reports are written under output_path, here the test's own folder.
    return QualityCheckExecutor(_Ctx(str(tmp_path)))


FRAME = pd.DataFrame({"id": [1, 2, 3]})
FAILING = {"row_count": {"min": 1000}}


def _run(executor, dq):
    return executor.run_dq_checks(FRAME, {"data_quality": dq}, "n")


def test_warn_only_reports_and_carries_on(executor):
    report = _run(
        executor, {"checks": FAILING, "quality_gate": {"max_errors": 0, "behavior": "warn_only"}}
    )
    assert report is not None and not report.passed


def test_a_blocking_gate_still_blocks(executor):
    with pytest.raises(QualityGateBlocked):
        _run(
            executor,
            {"checks": FAILING, "quality_gate": {"max_errors": 0, "behavior": "skip_downstream"}},
        )


def test_without_a_gate_failures_still_fail_the_node(executor):
    with pytest.raises(QualityChecksFailed):
        _run(executor, {"checks": FAILING})


# ── where a pipeline run's reports go (Ducta storage convention) ─────────────


def test_reports_default_to_visible_quality_dir(executor, tmp_path):
    _run(executor, {"checks": {"row_count": {"min": 1}}})
    assert (tmp_path / "base" / "quality").is_dir()
    assert not (tmp_path / "base" / ".quality").exists()


# ── a blocked node shows its checks (UX/DX review 2026-12-17) ────────────────


def test_a_blocking_gate_carries_its_report_and_prints_the_table(executor, capsys):
    """The table used to print only when every check passed: a blocked node said
    "1 ERROR failure(s) exceed max_errors 0" and never which check, or why."""
    with pytest.raises(QualityGateBlocked) as caught:
        _run(
            executor,
            {"checks": FAILING, "quality_gate": {"max_errors": 0, "behavior": "skip_downstream"}},
        )
    report = caught.value.report
    assert report is not None and not report.passed
    assert [r.check_name for r in report.results if not r.passed] == ["row_count"]
    out = capsys.readouterr().out
    assert "row_count" in out and "FAIL" in out


def test_checks_that_fail_with_no_gate_carry_their_report(executor, capsys):
    with pytest.raises(QualityChecksFailed) as caught:
        _run(executor, {"checks": FAILING})
    assert caught.value.report is not None
    assert "row_count" in capsys.readouterr().out
