"""The "EXECUTION SUMMARY" banner printed nothing under it (UX/DX review 2026-11-18).

It now lists every node in the order it ran: status, time and the rows it wrote.
"""

from __future__ import annotations

from types import SimpleNamespace

from ducta.console.ux.reporter import ConsoleReporter
from ducta.console.ux.rich_logger import RichLoggerManager
from ducta.core.execution.coordinator import ParallelCoordinator
from ducta.core.execution.state import ThreadSafeExecutionState


def _coordinator(fingerprints):
    coordinator = ParallelCoordinator.__new__(ParallelCoordinator)
    coordinator.context = SimpleNamespace(_output_fingerprints=fingerprints)
    return coordinator


def test_rows_follow_the_order_nodes_started_in():
    state = ThreadSafeExecutionState(["a", "b"], {})
    state.mark_completed(
        "load",
        {
            "status": "success",
            "start_time": 20.0,
            "end_time": 21.5,
            "config": {"outputs": ["gold.x"]},
        },
    )
    state.mark_completed(
        "extract",
        {
            "status": "success",
            "start_time": 10.0,
            "end_time": 12.0,
            "config": {"outputs": ["bronze.x"]},
        },
    )
    rows = _coordinator({"gold.x": {"row_count": 5}, "bronze.x": {"row_count": 508}})._summary_rows(
        state
    )
    assert rows == [
        ("extract", "success", 2.0, [("bronze.x", 508)]),
        ("load", "success", 1.5, [("gold.x", 5)]),
    ]


def test_classic_view_prints_one_line_per_node(capsys):
    RichLoggerManager.setup(file_logging=False)
    ConsoleReporter().run_summary(
        [("extract", "success", 2.0, [("bronze.x", 508)]), ("load", "skipped", 0.0, [])]
    )
    captured = capsys.readouterr()
    out = captured.out + captured.err  # the classic console writes to stderr
    line = next(ln for ln in out.splitlines() if "extract" in ln)
    assert "✓" in line and "2.00s" in line and "bronze.x" in line and "508 rows" in line
    assert "skipped" in next(ln for ln in out.splitlines() if "load" in ln)


def test_quiet_prints_nothing(capsys):
    RichLoggerManager.setup(quiet=True, file_logging=False)
    try:
        ConsoleReporter().run_summary([("extract", "success", 2.0, [])])
        captured = capsys.readouterr()
        assert "extract" not in captured.out + captured.err
    finally:
        RichLoggerManager.setup(file_logging=False)
