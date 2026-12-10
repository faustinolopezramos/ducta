"""The run ledger is cached on dict contexts too, not rebuilt per lookup."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from loguru import logger

from ducta.core.errors import PipelineExecutionError
from ducta.core.execution.runner import NodeExecutor
from ducta.core.ledger import RunLedger, ledger_for
from ducta.gate.exceptions import MissingDependencyError
from ducta.setting.dependency_inference import extract_input_keys


class TestLedgerIsCachedOnDictContexts:
    """`ledger_for` used to build a fresh ledger per call for dict contexts.

    `getattr`/`setattr` do not reach into a dict, and the `setattr` failure was
    swallowed — so every caller got its own instance. `_record_failures` lives
    per instance, which made `evidence_complete` permanently True and discarded
    every gap: the exact failure RunLedger exists to prevent, on the one context
    shape where it silently did not apply.
    """

    def test_same_ledger_is_returned(self):
        ctx: dict = {}
        assert ledger_for(ctx) is ledger_for(ctx)

    def test_gaps_recorded_through_one_handle_are_visible_from_another(self):
        ctx: dict = {}
        ledger_for(ctx).note_gap("output 'gold' not written")

        later = ledger_for(ctx)
        assert later.evidence_complete is False
        assert "output 'gold' not written" in later.record_failures[0]

    def test_object_contexts_are_unaffected(self):
        class Ctx:
            pass

        ctx = Ctx()
        assert ledger_for(ctx) is ledger_for(ctx)

    def test_note_gap_does_not_duplicate_the_same_reason(self):
        ledger = RunLedger({})
        ledger.note_gap("same reason")
        ledger.note_gap("same reason")
        assert ledger.record_failures == ["same reason"]
