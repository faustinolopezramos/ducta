"""The dependency graph: one reading of what waits for what, streams included.

Found 2026-12-15 on demo_ducta: a stream reading a dataset by name still needed
`after`, a stream's lookups on another pipeline's dimensions did not run that
pipeline first, and `after`/`depends_on` the data already implied were never
mentioned."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest

from ducta.setting.dependency_inference import merge_pipeline_depends_on
from ducta.setting.project.decompile import decompile
from ducta.setting.project.graph import build_graph, project_graph
from ducta.setting.project.loader import ProjectConfigError, compile_project, validate_project
from ducta.setting.project.wiring import dependency_notes

PROJECT = "version: 2\nproject: g\npaths: {input: data, output: out}\n"

CATALOG = """\
raw.shop.events: {format: json, path: data/events, schema: "id INT, amount DOUBLE"}
seed.shop.customers: {format: csv, path: data/customers}
dim.shop.customers: {format: delta}
bronze.shop.events: {format: delta}
silver.shop.events: {format: delta}
gold.shop.daily: {format: parquet}
silver.shop.merged:
  format: delta
  write: {mode: merge, merge: {keys: [id]}}
"""

DIMS = """\
requires_dates: false
nodes:
  load_dims:
    run: src.m:load
    inputs: {df: seed.shop.customers}
    outputs: [dim.shop.customers]
"""

LIVE = """\
requires_dates: false
nodes:
  land:
    kind: stream
    stream:
      input: raw.shop.events
      output: bronze.shop.events
  enrich:
    kind: stream
    stream:
      input: bronze.shop.events
      lookups: {customers: dim.shop.customers}
      transform: {key: enrich, module: src.m}
      output: silver.shop.events
"""

REPORT = """\
requires_dates: false
nodes:
  daily:
    run: src.m:daily
    inputs: {df: silver.shop.events}
    outputs: [gold.shop.daily]
"""


def _write(tmp_path: Path, pipelines: dict, catalog: str = CATALOG) -> Path:
    (tmp_path / "pipelines").mkdir(exist_ok=True)
    (tmp_path / "ducta.yaml").write_text(PROJECT)
    (tmp_path / "catalog.yaml").write_text(catalog)
    for name, text in pipelines.items():
        (tmp_path / "pipelines" / f"{name}.yaml").write_text(text)
    return tmp_path


def _shop(tmp_path: Path, **changes: str) -> Path:
    pipelines = {"dims": DIMS, "live": LIVE, "report": REPORT}
    pipelines.update(changes)
    return _write(tmp_path, pipelines)


def _notes(root: Path) -> dict:
    return {p.code: p for p in dependency_notes(validate_project(root))}


class TestStreamsJoinTheGraph:
    def test_a_stream_reading_a_named_dataset_waits_for_its_writer_with_no_after(self, tmp_path):
        graph = build_graph(validate_project(_shop(tmp_path)).pipelines)
        (edge,) = graph["live"].nodes["enrich"]
        assert (edge.source, edge.datasets, edge.declared) == (
            "land",
            ["bronze.shop.events"],
            False,
        )

    def test_the_stream_engine_gets_the_edge_in_the_compiled_node(self, tmp_path):
        docs = compile_project(validate_project(_shop(tmp_path)))
        assert docs["nodes_config"]["enrich"]["dependencies"] == ["land"]

    def test_decompiling_does_not_turn_a_deduced_edge_into_an_after(self, tmp_path):
        docs = compile_project(validate_project(_shop(tmp_path)))
        tree = decompile(docs, "g", [], [])
        assert "after" not in tree["pipelines"]["live"]["nodes"]["enrich"]

    def test_a_lookup_on_another_pipelines_dataset_runs_that_pipeline_first(self, tmp_path):
        project = validate_project(_shop(tmp_path))
        assert project_graph(project, "live")["pipelines"]["live"]["chain"] == ["dims", "live"]
        docs = compile_project(project)
        merged = merge_pipeline_depends_on(docs["pipelines_config"], docs["nodes_config"])
        assert merged["live"] == ["dims"]

    def test_a_batch_pipeline_reading_what_a_stream_writes_does_not_run_it(self, tmp_path):
        project = validate_project(_shop(tmp_path))
        (edge,) = build_graph(project.pipelines)["report"].depends_on
        assert (edge.source, edge.live, edge.waits) == ("live", True, False)
        assert project_graph(project, "report")["pipelines"]["report"]["chain"] == ["report"]
        docs = compile_project(project)
        merged = merge_pipeline_depends_on(docs["pipelines_config"], docs["nodes_config"])
        assert merged["report"] == []
        assert _notes(tmp_path)["graph.reads_live_data"].severity == "info"

    def test_reading_what_a_node_also_writes_is_no_edge(self, tmp_path):
        upsert = (
            "requires_dates: false\nnodes:\n  upsert:\n    run: src.m:upsert\n"
            "    inputs: {df: silver.shop.merged}\n    outputs: [silver.shop.merged]\n"
        )
        graph = build_graph(validate_project(_shop(tmp_path, upsert=upsert)).pipelines)
        assert graph["upsert"].nodes["upsert"] == []


class TestCheckSaysWhatTheFilesNeedNotSay:
    def test_an_after_the_data_implies_is_a_note(self, tmp_path):
        live = LIVE.replace("  enrich:\n", "  enrich:\n    after: [land]\n")
        note = _notes(_shop(tmp_path, live=live))["graph.redundant_after"]
        assert note.severity == "info" and "you can remove it" in note.message
        assert note.node == "enrich"

    def test_a_depends_on_the_data_implies_is_a_note(self, tmp_path):
        note = _notes(_shop(tmp_path, live="depends_on: [dims]\n" + LIVE))[
            "graph.redundant_depends_on"
        ]
        assert note.severity == "info" and "dim.shop.customers" in note.message

    def test_a_depends_on_with_no_data_behind_it_is_a_warning(self, tmp_path):
        note = _notes(_shop(tmp_path, report="depends_on: [dims]\n" + REPORT))[
            "graph.unbacked_depends_on"
        ]
        assert note.severity == "warning" and "reads no dataset 'dims' writes" in note.message

    def test_a_stream_reading_a_path_another_writes_is_told_to_name_it(self, tmp_path):
        paths = """\
requires_dates: false
nodes:
  first:
    kind: stream
    stream:
      input: raw.shop.events
      output: {format: delta, path: out/bronze/x}
  second:
    kind: stream
    stream:
      input: {format: delta_stream, path: out/bronze/x/}
      output: {format: delta, path: out/silver/x}
"""
        note = _notes(_write(tmp_path, {"paths": paths}))["graph.same_path"]
        assert note.severity == "warning" and "name the dataset in the catalog" in note.message
        assert build_graph(validate_project(tmp_path).pipelines)["paths"].nodes["second"] == []

    def test_an_after_on_the_shared_path_quiets_it(self, tmp_path):
        paths = """\
requires_dates: false
nodes:
  first:
    kind: stream
    stream:
      input: raw.shop.events
      output: {format: delta, path: out/bronze/x}
  second:
    kind: stream
    after: [first]
    stream:
      input: {format: delta_stream, path: out/bronze/x}
      output: {format: delta, path: out/silver/x}
"""
        assert "graph.same_path" not in _notes(_write(tmp_path, {"paths": paths}))

    def test_a_project_without_declarations_has_no_notes(self, tmp_path):
        assert set(_notes(_shop(tmp_path))) == {"graph.reads_live_data"}


def test_pipelines_waiting_for_each_other_through_data_is_an_error(tmp_path):
    a = (
        "requires_dates: false\nnodes:\n  a1:\n    run: src.m:f\n"
        "    inputs: {df: silver.shop.events}\n    outputs: [gold.shop.daily]\n"
    )
    b = (
        "requires_dates: false\nnodes:\n  b1:\n    run: src.m:f\n"
        "    inputs: {df: gold.shop.daily}\n    outputs: [silver.shop.events]\n"
    )
    with pytest.raises(ProjectConfigError) as e:
        validate_project(_write(tmp_path, {"a": a, "b": b}))
    assert any("pipelines depend on each other" in str(p) for p in e.value.problems)


class TestConfigGraph:
    def _run(self, root: Path, capsys, **args) -> str:
        from ducta.console.commands.config_cmds import _graph

        namespace = Namespace(env=None, pipeline=None, output_format="rich")
        for key, value in args.items():
            setattr(namespace, key, value)
        assert _graph(root, namespace) == 0
        return capsys.readouterr().out

    def test_it_says_why_each_edge_exists(self, tmp_path, capsys):
        out = self._run(_shop(tmp_path), capsys)
        assert "runs after  dims  (deduced from dim.shop.customers)" in out
        assert "after land  (deduced from bronze.shop.events)" in out
        assert "reads live  live  (a stream writes silver.shop.events: not run first)" in out

    def test_with_a_pipeline_it_shows_what_start_runs(self, tmp_path, capsys):
        out = self._run(_shop(tmp_path), capsys, pipeline="live")
        assert "`ducta start --pipeline live` runs: dims → live" in out
        assert "report" not in out

    def test_json(self, tmp_path, capsys):
        data = json.loads(self._run(_shop(tmp_path), capsys, output_format="json"))
        (edge,) = data["pipelines"]["live"]["depends_on"]
        assert edge == {
            "source": "dims",
            "target": "live",
            "datasets": ["dim.shop.customers"],
            "declared": False,
            "live": False,
            "inferred": True,
        }
        assert data["pipelines"]["live"]["chain"] == ["dims", "live"]
