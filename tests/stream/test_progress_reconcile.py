"""A short stream's closing totals are complete (UX/DX review 2026-12-17).

Spark delivers progress events to listeners asynchronously: an ``available_now``
query ended before its last events arrived, and the hybrid template's summary said
"1 batch, 3 rows" of a run that wrote 5 batches and 15 rows. The driver's
``recentProgress`` fills in what the listener missed.
"""

from __future__ import annotations

from ducta.stream.progress_listener import StreamingProgressSink


def _progress(batch_id, rows, name="q"):
    return {"name": name, "batchId": batch_id, "numInputRows": rows, "durationMs": {}}


def test_reconcile_adds_the_batches_the_listener_missed():
    sink = StreamingProgressSink()
    sink.record(_progress(0, 3))

    sink.reconcile("q", [_progress(b, 3) for b in range(5)])

    assert sink.totals("q") == {"rows": 15.0, "batches": 5}


def test_reconcile_never_counts_a_batch_twice():
    sink = StreamingProgressSink()
    for b in range(3):
        sink.record(_progress(b, 2))

    sink.reconcile("q", [_progress(b, 2) for b in range(3)])

    assert sink.totals("q") == {"rows": 6.0, "batches": 3}


def test_the_reconciled_batches_reach_the_journal_listener():
    sink = StreamingProgressSink()
    seen = []
    sink.listener = lambda name, summary: seen.append(summary["batchId"])
    sink.record(_progress(0, 1))

    sink.reconcile("q", [_progress(0, 1), _progress(1, 1)])

    assert seen == [0, 1]


def test_a_late_event_after_forget_does_not_start_a_new_count():
    sink = StreamingProgressSink()
    sink.record(_progress(0, 1))
    sink.forget("q")

    sink.record(_progress(1, 1))

    assert sink.totals("q") is None


def test_another_querys_reports_are_ignored():
    sink = StreamingProgressSink()

    sink.reconcile("q", [_progress(0, 4, name="other")])

    assert sink.totals("q") is None
