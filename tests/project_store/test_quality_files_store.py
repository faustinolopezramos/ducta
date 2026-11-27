"""The web app edits nodes through the project store: checks that live in
quality/pipelines/ must be written back there, never moved inline (which the loader
then rejects as a block written in two places)."""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

from ducta.project_store.store import V2ProjectStore
from ducta.setting.project.loader import compile_project

PROJECT = "version: 2\nproject: q\npaths: {input: data, output: out}\n"
CATALOG = (
    "raw.shop.orders: {format: csv, path: data/orders.csv}\n"
    "silver.shop.orders: {format: parquet}\n"
    "gold.shop.daily: {format: parquet}\n"
)
PIPELINE = """\
requires_dates: false
nodes:
  clean:
    run: pipelines.shop:clean
    inputs: {orders: raw.shop.orders}
    outputs: [silver.shop.orders]
  daily:
    run: pipelines.shop:daily
    inputs: {orders: silver.shop.orders}
    outputs: [gold.shop.daily]
"""
# Written by hand, with a comment the store must keep.
PIPELINE_QUALITY = """\
clean:
  quality:
    # amount is never missing
    null_rate: {columns: [amount], threshold: 0.0}
    gate: {max_errors: 0}
"""
NODE_QUALITY = "quality:\n  row_count: {min: 1}\n"


def _store(tmp_path: Path) -> V2ProjectStore:
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "ducta.yaml").write_text(PROJECT)
    (tmp_path / "catalog.yaml").write_text(CATALOG)
    (tmp_path / "pipelines" / "shop.yaml").write_text(PIPELINE)
    (tmp_path / "quality" / "pipelines" / "shop").mkdir(parents=True)
    (tmp_path / "quality" / "pipelines" / "shop.yaml").write_text(PIPELINE_QUALITY)
    (tmp_path / "quality" / "pipelines" / "shop" / "daily.yaml").write_text(NODE_QUALITY)
    return V2ProjectStore(tmp_path)


def _nodes(store: V2ProjectStore):
    return compile_project(store.project())["nodes_config"]


def _pipeline_nodes(root: Path):
    return yaml.safe_load((root / "pipelines" / "shop.yaml").read_text())["nodes"]


def test_a_changed_check_is_written_to_its_quality_file(tmp_path):
    store = _store(tmp_path)
    spec = copy.deepcopy(_nodes(store)["clean"])
    spec["data_quality"]["checks"]["null_rate"]["threshold"] = 0.1
    store.save_node("clean", spec, pipeline="shop")

    assert "quality" not in _pipeline_nodes(tmp_path)["clean"]
    written = yaml.safe_load((tmp_path / "quality/pipelines/shop.yaml").read_text())
    assert written["clean"]["quality"]["checks"]["null_rate"]["threshold"] == 0.1
    assert _nodes(store)["clean"]["data_quality"]["checks"]["null_rate"]["threshold"] == 0.1


def test_checks_sent_back_unchanged_keep_their_written_form(tmp_path):
    store = _store(tmp_path)
    store.save_node("clean", copy.deepcopy(_nodes(store)["clean"]), pipeline="shop")
    assert (tmp_path / "quality/pipelines/shop.yaml").read_text() == PIPELINE_QUALITY


def test_removing_a_node_s_checks_removes_its_quality_file(tmp_path):
    store = _store(tmp_path)
    spec = copy.deepcopy(_nodes(store)["daily"])
    spec.pop("data_quality")
    store.save_node("daily", spec, pipeline="shop")
    assert not (tmp_path / "quality/pipelines/shop/daily.yaml").exists()
    assert "data_quality" not in _nodes(store)["daily"]


def test_deleting_a_node_takes_its_checks_with_it(tmp_path):
    store = _store(tmp_path)
    store.delete_node("daily")
    assert not (tmp_path / "quality/pipelines/shop/daily.yaml").exists()


def test_deleting_the_pipeline_deletes_its_quality_files(tmp_path):
    store = _store(tmp_path)
    store.delete_pipeline("shop")
    assert not (tmp_path / "quality/pipelines/shop.yaml").exists()
    assert not (tmp_path / "quality/pipelines/shop/daily.yaml").exists()


def test_saving_the_whole_document_keeps_the_checks_where_they_live(tmp_path):
    store = _store(tmp_path)
    before = compile_project(store.project())
    store.save_document("nodes", copy.deepcopy(before["nodes_config"]))

    # (Outputs gain an explicit write_mode: append on any whole-document save.)
    assert compile_project(store.project())["nodes_config"] == before["nodes_config"]
    assert "quality" not in _pipeline_nodes(tmp_path)["clean"]
    assert (tmp_path / "quality/pipelines/shop/daily.yaml").exists()
