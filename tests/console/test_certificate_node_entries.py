"""Certificates list each node once, interrupted nodes included."""

from __future__ import annotations

import textwrap
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest


class TestOneCertificateEntryPerNode:
    def test_the_first_record_of_a_node_is_kept(self):
        from ducta.core.ledger import RunLedger

        ledger = RunLedger(SimpleNamespace())
        ledger.record_node(name="extract", status="failed", error="timeout exceeded (2s)")
        ledger.record_node(name="extract", status="failed", error="was cancelled")
        ledger.record_node(name="load", status="success")

        names = [(r["name"], r["error"]) for r in ledger.node_details]
        assert names == [("extract", "timeout exceeded (2s)"), ("load", None)]


class TestAnInterruptedNodeIsInTheCertificate:
    def test_hard_cancel_records_the_node_and_a_gap(self, monkeypatch):
        from ducta.core.execution import coordinator as module
        from ducta.core.execution.coordinator import ParallelCoordinator
        from ducta.core.ledger import RunLedger

        monkeypatch.setattr(module, "cancel_node", lambda context, node: None)
        context = SimpleNamespace(nodes_config={"extract": {"output": ["bronze.x"]}})
        ledger = RunLedger(context)
        coordinator = ParallelCoordinator.__new__(ParallelCoordinator)
        coordinator.context = context
        coordinator._ledger = ledger
        future = SimpleNamespace(cancel=lambda: False)

        coordinator.cancel_all([(future, {"node_name": "extract", "start_time": 0.0})], hard=True)

        assert [(r["name"], r["status"]) for r in ledger.node_details] == [("extract", "failed")]
        assert not ledger.evidence_complete
