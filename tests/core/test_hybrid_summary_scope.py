"""The summary after a hybrid's batch phase says it is one (UX/DX review 2026-12-17).

It said "EXECUTION SUMMARY • 4 nodes" for a five-node pipeline, as if the stream
node were not part of it.
"""

from __future__ import annotations

from types import SimpleNamespace

from ducta.core.execution import coordinator as coord


class _Reporter:
    def __init__(self):
        self.sections = []

    def section(self, kind, title, subtitle=None):
        self.sections.append(subtitle)

    def run_summary(self, rows):
        pass

    def models_registered(self, registered):
        pass


def _summary(monkeypatch, scope):
    reporter = _Reporter()
    monkeypatch.setattr(coord, "get_reporter", lambda: reporter)
    me = SimpleNamespace(
        context=SimpleNamespace(_ducta_summary_scope=scope),
        _summary_rows=lambda state: [("a", "success", 1.0, []), ("b", "success", 1.0, [])],
        _registered_models=lambda: [],
    )
    coord.ParallelCoordinator._print_summary(me, None)
    return reporter.sections


def test_a_batch_run_counts_its_nodes(monkeypatch):
    assert _summary(monkeypatch, None) == ["2 nodes"]


def test_a_hybrid_batch_phase_says_so(monkeypatch):
    assert _summary(monkeypatch, "batch phase · 2 of 3 nodes") == ["batch phase · 2 of 3 nodes"]
