"""The stream journal rotates without losing totals and prunes old runs.

Regressions for the 2026-11-12 review of ducta.stream (no Spark needed).

The micro-batch writes are tested on a real session in
tests/integration/test_streaming_review_2026_11_12_live.py.
"""

from __future__ import annotations

import os

from ducta.stream import journal


def test_rotation_keeps_the_runs_totals(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "MAX_BATCHES_BYTES", 2000)
    run = journal.StreamRunJournal(str(tmp_path), "p", "run1", "exec1", ["clean"])
    for batch in range(200):
        run.record("progress", {"node": "clean", "batch_id": batch, "rows": 10})
        run.record(
            "batch",
            {
                "node": "clean",
                "batch_id": batch,
                "rows_written": 9,
                "rows_quarantined": 1,
                "gate": "pass",
            },
        )
    totals = journal.summarize(run.dir)["clean"]
    assert (totals["batches"], totals["rows_in"]) == (200, 2000)
    assert (totals["rows_written"], totals["rows_quarantined"]) == (1800, 200)
    assert (totals["first_batch"], totals["last_batch"], totals["gate"]) == (0, 199, {"pass": 200})


def test_old_finished_runs_are_pruned_but_never_a_running_one(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "KEEP_RUNS", 2)
    old_running = journal.StreamRunJournal(str(tmp_path), "p", "r0", "e0", ["n"])
    old_running.run["started_at"] = "2000-01-01T00:00:00+00:00"
    old_running._write_run()  # still "starting", its process (this one) alive
    for i in range(1, 5):
        done = journal.StreamRunJournal(str(tmp_path), "p", f"r{i}", f"e{i}", ["n"])
        done.run["started_at"] = f"2026-11-1{i}T00:00:00+00:00"
        done.set_status("completed")
    journal.prune_runs(str(tmp_path), "p", keep=2)
    left = sorted(os.listdir(tmp_path / "p"))
    assert left == ["r0", "r3", "r4"]
