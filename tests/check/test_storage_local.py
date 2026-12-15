"""Round trips of the context-aware quality store (review 2026-12-09: 62% covered).

Every kind of record — report, baseline, history, gate result — goes in and comes back
the same, in JSON and in parquet through Spark; listing and deleting answer for what is
on disk.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ducta.check.storage import ContextAwareStorageBackend


def _report(run_id: str) -> dict:
    return {
        "run_id": run_id,
        "dataset_name": "orders",
        "passed": False,
        "score": 0.5,
        "results": [{"check_name": "range", "passed": False, "details": {"max": 100.0}}],
        "persistence_warnings": [],
    }


@pytest.fixture(scope="module")
def spark():
    pytest.importorskip("pyspark", minversion="3.5")
    from pyspark.sql import SparkSession

    return SparkSession.builder.master("local[1]").getOrCreate()


@pytest.fixture(params=["json", "parquet"])
def store(request, tmp_path):
    context = SimpleNamespace(output_path=str(tmp_path), spark=None)
    if request.param == "parquet":
        context.spark = request.getfixturevalue("spark")
    return ContextAwareStorageBackend(context, format=request.param, base_path=str(tmp_path / "q"))


def test_a_report_comes_back_as_saved(store):
    store.save_report(_report("run-1"), "run-1", "orders", "etl")
    loaded = store.load_report("run-1", "orders", "etl")
    assert loaded["passed"] is False and loaded["score"] == 0.5
    assert loaded["results"][0]["details"] == {"max": 100.0}
    assert loaded["persistence_warnings"] == []


def test_a_missing_report_is_none(store):
    assert store.load_report("nope", "orders", "etl") is None


def test_baseline_and_history_come_back_as_saved(store):
    baseline = {"amount": {"mean": 10.0, "std": 2.0}}
    store.save_baseline(baseline, "orders", "etl")
    assert store.load_baseline("orders", "etl") == baseline

    assert store.load_history("orders", "etl") is None
    store.append_history("orders", {"run_id": "a", "score": 1.0}, "etl")
    store.append_history("orders", {"run_id": "b", "score": 0.5}, "etl")
    assert [h["run_id"] for h in store.load_history("orders", "etl")] == ["a", "b"]


def test_a_gate_result_comes_back_with_its_rules(store):
    gate = {"gate_name": "g", "action": "block", "triggered_rules": ["max_errors"], "score": 0.5}
    store.save_gate_result(dict(gate), "run-1", "orders", "etl")
    assert store.load_gate_result("run-1", "orders", "etl")["triggered_rules"] == ["max_errors"]
    assert store.load_gate_result("other", "orders", "etl") is None


def test_listing_and_deleting_answer_for_what_is_on_disk(store):
    for run_id in ("run-1", "run-2"):
        store.save_report(_report(run_id), run_id, "orders", "etl")
    assert store.list_reports("orders", "etl") == ["run-1", "run-2"]
    assert set(store.list_reports_by_recency("orders", "etl")) == {"run-1", "run-2"}
    assert store.list_datasets("etl") == ["orders"]
    assert store.list_datasets() == ["etl/orders"]
    assert store.list_datasets("other") == []

    assert store.delete_report("run-1", "orders", "etl") is True
    assert store.delete_report("run-1", "orders", "etl") is False
    assert store.list_reports("orders", "etl") == ["run-2"]


def test_a_cloud_root_does_not_list_or_delete(tmp_path):
    store = ContextAwareStorageBackend(
        SimpleNamespace(output_path=str(tmp_path)), format="parquet", base_path="s3://b/q"
    )
    assert store.list_reports("orders") == []
    assert store.list_reports_by_recency("orders") == []
    assert store.list_datasets() == []
    assert store.delete_report("r", "orders") is False


def test_without_a_base_path_reports_go_under_the_output_path(tmp_path):
    store = ContextAwareStorageBackend(SimpleNamespace(output_path=str(tmp_path)), format="json")
    store.save_report(_report("r"), "r", "orders", "etl")
    assert (tmp_path / "quality" / "etl" / "orders" / "reports" / "r.json").exists()
