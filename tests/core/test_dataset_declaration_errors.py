"""Malformed dataset declarations and missing inputs are reported, never silent."""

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


@contextmanager
def captured_warnings():
    """Collect loguru WARNING records from ``ducta``.

    Two wrinkles: loguru does not feed pytest's ``caplog``, and ``ducta``
    disables its own logger at import (the standard library pattern — the CLI
    and API re-enable it), so a sink alone would see nothing.
    """
    records: list = []
    sink_id = logger.add(lambda msg: records.append(msg), level="WARNING", format="{message}")
    logger.enable("ducta")
    try:
        yield records
    finally:
        logger.disable("ducta")
        logger.remove(sink_id)


class TestMalformedDatasetDeclarationsAreNotSilent:
    """A dict `input` whose values are not dataset keys erased every edge.

    `gate.input._get_input_keys` raises ConfigurationError on the same value, so
    the DAG ran the node concurrently with its producer and only then failed.
    Inference still cannot raise (it runs in read-only paths), but it no longer
    stays quiet.
    """

    def test_a_named_map_with_a_non_string_value_warns(self):
        cfg = {"input": {"sales": "ds1", "threshold": 10}}
        with captured_warnings() as warnings:
            assert extract_input_keys(cfg, node="consumer") == []
        assert any("consumer" in str(w) for w in warnings)

    def test_a_well_formed_named_map_still_resolves(self):
        cfg = {"input": {"sales": "ds1", "returns": "ds2"}}
        assert extract_input_keys(cfg, node="consumer") == ["ds1", "ds2"]

    def test_an_inline_connector_config_is_not_read_as_dataset_keys(self):
        """`{format: csv, path: ...}` values are a format and a path, not datasets."""
        cfg = {"input": {"format": "file_stream", "options": {"path": "/data/in"}}}
        with captured_warnings() as warnings:
            assert extract_input_keys(cfg, node="streamer") == []
        assert warnings == []  # a known shape, not a mistake to warn about


class TestOnMissingInputNamesTheDecision:
    """`fail_fast: true` was the setting that made a node *not* fail.

    It raises MissingDependencyError, which the coordinator treats as a skip
    ("Never a failure"). `fail_fast` decides whether to pre-check; it never
    decided what a missing input means. `on_missing_input` does.
    """

    @staticmethod
    def _loader(**global_config):
        from ducta.gate.input import InputLoader

        ctx = {
            "input_config": {},  # nothing resolves → every input is "missing"
            "global_config": global_config,
        }
        return InputLoader(ctx)

    def test_default_is_a_skip(self):
        loader = self._loader()
        with pytest.raises(MissingDependencyError):
            loader.load_inputs({"input": ["absent_ds"]}, "consumer")

    def test_explicit_skip_is_a_skip(self):
        loader = self._loader()
        with pytest.raises(MissingDependencyError):
            loader.load_inputs({"input": ["absent_ds"], "on_missing_input": "skip"}, "consumer")

    def test_fail_aborts_the_run_instead(self):
        from ducta.gate.exceptions import ReadOperationError

        loader = self._loader()
        with pytest.raises(ReadOperationError) as excinfo:
            loader.load_inputs({"input": ["absent_ds"], "on_missing_input": "fail"}, "consumer")
        assert "on_missing_input=fail" in str(excinfo.value)
        assert not isinstance(excinfo.value, MissingDependencyError)

    def test_an_unknown_value_falls_back_to_skip_and_says_so(self):
        loader = self._loader()
        with captured_warnings() as warnings:
            with pytest.raises(MissingDependencyError):
                loader.load_inputs({"input": ["absent_ds"], "on_missing_input": "halt"}, "consumer")
        assert any("on_missing_input" in str(w) for w in warnings)
