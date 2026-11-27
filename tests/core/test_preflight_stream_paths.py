"""A stream that reads or writes a catalog dataset by its path is not connected to the
nodes on the other side: the preflight says which dataset that path is."""

from __future__ import annotations

from types import SimpleNamespace

from ducta.core.preflight import PreflightReport, _check_stream_paths_named


def _context(output_config=None, input_config=None):
    return SimpleNamespace(
        execution_mode="local",
        output_path="out",
        output_config=output_config or {},
        input_config=input_config or {},
        pipelines={},
        nodes_config={},
        global_config={"env": "dev"},
    )


def _check(context, nodes):
    report = PreflightReport(pipeline_name="p")
    _check_stream_paths_named(report, context, nodes)
    return report


def _stream(output):
    return {"type": "streaming", "input": {"format": "rate"}, "output": output}


def test_a_sink_on_a_catalog_dataset_path_is_a_warning_naming_it():
    report = _check(
        _context(input_config={"bronze.shop.events": {"format": "delta"}}),
        {"land": _stream({"format": "delta", "path": "out/dev/bronze/shop/events/"})},
    )
    (warning,) = report.warnings
    assert warning.startswith("Node 'land' writes out/dev/bronze/shop/events/")
    assert "← that is where catalog dataset 'bronze.shop.events' lives" in warning
    assert "`output: bronze.shop.events`" in warning
    assert report.errors == []


def test_a_named_sink_or_another_path_says_nothing():
    context = _context(input_config={"bronze.shop.events": {"format": "delta"}})
    named = {
        "dataset": "bronze.shop.events",
        "format": "delta",
        "path": "out/dev/bronze/shop/events",
    }
    assert _check(context, {"land": _stream(named)}).warnings == []
    other = {"format": "delta", "path": "out/dev/elsewhere"}
    assert _check(context, {"land": _stream(other)}).warnings == []


def test_batch_nodes_are_not_looked_at():
    context = _context(output_config={"s.t.a": {"filepath": "out/x"}})
    assert _check(context, {"n": {"output": ["s.t.a"]}}).warnings == []
