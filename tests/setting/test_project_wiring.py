"""Wiring nodes together: one way to connect them (catalog names, streams included), a
pipeline type that cannot contradict its nodes, and advice about connections that load
but read nothing."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ducta.setting.dependency_inference import (
    extract_output_keys,
    infer_pipeline_depends_on,
    infer_pipeline_edges,
)
from ducta.setting.project.decompile import canonical, decompile, first_difference
from ducta.setting.project.loader import (
    ProjectConfigError,
    compile_project,
    validate_project,
)
from ducta.setting.project.wiring import wiring_problems

PROJECT = "version: 2\nproject: w\npaths: {input: data, output: out}\n"

CATALOG = """\
raw.shop.events: {format: json, path: data/events, schema: "id INT, amount DOUBLE"}
bronze.shop.events: {format: delta}
bronze.shop.orders: {format: parquet}
silver.shop.orders: {format: parquet}
silver.shop.totals: {format: parquet, write: {mode: overwrite}}
silver.shop.merged:
  format: delta
  write: {mode: merge, merge: {keys: [id]}}
jdbc.shop.customers: {format: jdbc, table: customers}
"""


def _project(tmp_path: Path, pipelines: dict, catalog: str = CATALOG) -> Path:
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "ducta.yaml").write_text(PROJECT)
    (tmp_path / "catalog.yaml").write_text(catalog)
    for name, text in pipelines.items():
        (tmp_path / "pipelines" / f"{name}.yaml").write_text(text)
    return tmp_path


def _problems(tmp_path: Path, pipelines: dict, catalog: str = CATALOG) -> list:
    with pytest.raises(ProjectConfigError) as e:
        validate_project(_project(tmp_path, pipelines, catalog))
    return [str(p) for p in e.value.problems]


STREAM = """\
requires_dates: false
nodes:
  land:
    kind: stream
    stream:
      input: {input}
      output: {output}
"""


def _stream(input: str = "raw.shop.events", output: str = "bronze.shop.events") -> str:
    return STREAM.replace("{input}", input).replace("{output}", output)


READER = """\
requires_dates: false
nodes:
  clean:
    run: pipelines.shop:clean
    inputs: {df: bronze.shop.events}
    outputs: [silver.shop.orders]
"""


class TestStreamsNameCatalogDatasets:
    def test_a_named_sink_and_source_compile_to_the_inline_specs_the_engine_runs(self, tmp_path):
        docs = compile_project(
            validate_project(_project(tmp_path, {"live": _stream(), "batch": READER}))
        )
        node = docs["nodes_config"]["land"]
        assert node["input"] == {
            "dataset": "raw.shop.events",
            "format": "file_stream",
            "file_format": "json",
            "schema": "id INT, amount DOUBLE",
            "path": "data/events",
        }
        assert node["output"] == {
            "dataset": "bronze.shop.events",
            "format": "delta",
            # Where a batch node reading bronze.shop.events looks for it.
            "path": "${output_path}/${environment}/bronze/shop/events",
        }
        assert docs["input_config"]["bronze.shop.events"]["filepath"] == node["output"]["path"]

    def test_a_merge_dataset_becomes_a_merge_sink(self, tmp_path):
        docs = compile_project(
            validate_project(_project(tmp_path, {"live": _stream(output="silver.shop.merged")}))
        )
        sink = docs["nodes_config"]["land"]["output"]
        assert sink["mode"] == "merge" and sink["merge"]["keys"] == ["id"]

    def test_the_stream_is_the_producer_other_nodes_read_from(self, tmp_path):
        project = validate_project(_project(tmp_path, {"live": _stream(), "batch": READER}))
        assert wiring_problems(project) == []  # bronze.shop.events has a writer

    def test_two_writers_of_one_dataset_are_caught_for_streams_too(self, tmp_path):
        other = READER.replace("[silver.shop.orders]", "[bronze.shop.events]").replace(
            "bronze.shop.events}", "silver.shop.orders}"
        )
        problems = _problems(tmp_path, {"live": _stream(), "batch": other})
        assert any("written by both" in p for p in problems)

    def test_a_dataset_not_in_the_catalog_is_an_error_with_a_suggestion(self, tmp_path):
        problems = _problems(tmp_path, {"live": _stream(output="bronze.shop.event")})
        assert any("'bronze.shop.event', which is not in the catalog" in p for p in problems)
        assert any("did you mean 'bronze.shop.events'" in p for p in problems)

    @pytest.mark.parametrize(
        "output, expected",
        [
            ("silver.shop.totals", "write.mode is 'overwrite'"),
            ("jdbc.shop.customers", "a jdbc dataset"),
        ],
    )
    def test_a_sink_a_stream_cannot_write_is_an_error(self, tmp_path, output, expected):
        problems = _problems(tmp_path, {"live": _stream(output=output)})
        assert any(expected in p for p in problems), problems

    def test_a_file_source_without_a_schema_is_an_error(self, tmp_path):
        problems = _problems(tmp_path, {"live": _stream(input="bronze.shop.orders")})
        assert any("cannot infer one" in p for p in problems), problems

    def test_outputs_on_a_stream_node_is_an_error_that_says_what_to_write(self, tmp_path):
        text = (
            _stream(output="{format: delta, path: out/x}") + "    outputs: [bronze.shop.events]\n"
        )
        problems = _problems(tmp_path, {"live": text})
        assert any("stream: {output: bronze.shop.events}" in p for p in problems), problems

    def test_a_stream_sink_creates_no_wait_between_pipelines(self, tmp_path):
        # A batch pipeline reading what a stream writes reads what has landed; waiting
        # for a stream that never ends would block it.
        docs = compile_project(
            validate_project(_project(tmp_path, {"live": _stream(), "batch": READER}))
        )
        assert extract_output_keys(docs["nodes_config"]["land"], node="land") == [
            "bronze.shop.events"
        ]
        pipelines, nodes = docs["pipelines_config"], docs["nodes_config"]
        assert infer_pipeline_edges(pipelines, nodes)["batch"] == [
            ("live", "bronze.shop.events", True)
        ]
        assert infer_pipeline_depends_on(pipelines, nodes)["batch"] == []

    def test_decompile_keeps_the_dataset_names(self, tmp_path):
        (tmp_path / "a").mkdir()
        root = _project(tmp_path / "a", {"live": _stream(), "batch": READER})
        before = compile_project(validate_project(root))
        problems: list = []
        tree = decompile(before, "w", problems, [])
        assert problems == []
        stream = tree["pipelines"]["live"]["nodes"]["land"]["stream"]
        assert stream["input"] == "raw.shop.events"
        assert stream["output"] == "bronze.shop.events"
        assert "type" not in tree["pipelines"]["live"]  # deduced again: streaming

        again = tmp_path / "b"
        (again / "pipelines").mkdir(parents=True)
        (again / "ducta.yaml").write_text(
            yaml.safe_dump({k: v for k, v in tree.items() if k not in ("catalog", "pipelines")})
        )
        (again / "catalog.yaml").write_text(yaml.safe_dump(tree["catalog"]))
        for name, pipeline in tree["pipelines"].items():
            (again / "pipelines" / f"{name}.yaml").write_text(yaml.safe_dump(pipeline))
        after = compile_project(validate_project(again))
        assert first_difference(canonical(before), canonical(after)) is None


class TestPipelineType:
    @pytest.mark.parametrize(
        "pipelines, expected",
        [
            ({"p": READER}, "batch"),
            ({"p": _stream()}, "streaming"),
            (
                {
                    "p": READER.replace("requires_dates: false\n", "requires_dates: false\n")
                    + "  score:\n    ml_stage: serving\n    model: {name: m, stage: production}\n"
                    "    inputs: [silver.shop.orders]\n"
                },
                "ml",
            ),
        ],
    )
    def test_it_is_deduced_from_the_nodes(self, tmp_path, pipelines, expected):
        docs = compile_project(validate_project(_project(tmp_path, pipelines)))
        assert docs["pipelines_config"]["p"]["type"] == expected

    def test_streams_and_batch_nodes_together_are_hybrid(self, tmp_path):
        text = _stream(input="bronze.shop.orders", output="bronze.shop.events")
        text += READER.split("nodes:\n", 1)[1].replace("bronze.shop.events}", "raw.shop.events}")
        catalog = CATALOG.replace(
            "bronze.shop.orders: {format: parquet}",
            'bronze.shop.orders: {format: parquet, schema: "id INT"}',
        )
        docs = compile_project(validate_project(_project(tmp_path, {"p": text}, catalog)))
        assert docs["pipelines_config"]["p"]["type"] == "hybrid"

    def test_a_declared_type_that_cannot_run_the_nodes_is_an_error_on_its_line(self, tmp_path):
        problems = _problems(tmp_path, {"live": "type: batch\n" + _stream()})
        assert any(
            p.startswith("pipelines/live.yaml:1")
            and "stream node(s) 'land' need the streaming executor" in p
            and "set type: streaming" in p
            for p in problems
        ), problems

    def test_streaming_with_a_batch_node_is_an_error(self, tmp_path):
        problems = _problems(tmp_path, {"p": "type: streaming\n" + READER})
        assert any("'clean' are not streams" in p for p in problems), problems

    def test_a_declared_type_that_agrees_is_kept(self, tmp_path):
        docs = compile_project(validate_project(_project(tmp_path, {"p": "type: ml\n" + READER})))
        assert docs["pipelines_config"]["p"]["type"] == "ml"

    def test_hybrid_without_streams_is_a_warning_not_an_error(self, tmp_path):
        project = validate_project(_project(tmp_path, {"p": "type: hybrid\n" + READER}))
        (problem,) = [p for p in wiring_problems(project) if p.code.startswith("wiring.hybrid")]
        assert problem.file == "pipelines/p.yaml" and problem.line == 1
        assert "it is deduced: batch" in problem.message


class TestHybridOrder:
    def test_a_batch_node_cannot_read_a_stream_of_its_own_hybrid_pipeline(self, tmp_path):
        text = _stream() + READER.split("nodes:\n", 1)[1]
        problems = _problems(tmp_path, {"p": text})
        assert any(
            "node 'clean' reads 'bronze.shop.events'" in p
            and "← stream node 'land' of this hybrid pipeline writes it" in p
            for p in problems
        ), problems


class TestUnproducedInputs:
    def test_a_dataset_nothing_writes_and_with_no_path_is_a_warning_with_a_suggestion(
        self, tmp_path
    ):
        text = READER.replace("bronze.shop.events}", "silver.shop.order}").replace(
            "[silver.shop.orders]", "[bronze.shop.orders]"
        )
        writer = (
            READER.replace("clean:", "make:")
            .replace("[silver.shop.orders]", "[silver.shop.orders]")
            .replace("df: bronze.shop.events", "df: raw.shop.events")
        )
        catalog = CATALOG + "silver.shop.order: {format: parquet}\n"
        project = validate_project(_project(tmp_path, {"a": text, "b": writer}, catalog))
        (problem,) = wiring_problems(project)
        assert problem.severity == "warning" and problem.code == "wiring.unproduced_input"
        assert problem.file == "pipelines/a.yaml" and problem.node == "clean"
        lines = problem.message.splitlines()
        assert lines[0] == "node 'clean' reads 'silver.shop.order'"  # location: file/line
        assert "<paths.output>/<env>/silver/shop/order" in lines[1]
        assert "did you mean 'silver.shop.orders', which node 'make' writes?" in lines[2]

    def test_a_source_with_its_own_path_or_table_is_not_flagged(self, tmp_path):
        text = READER.replace("bronze.shop.events}", "raw.shop.events}")
        project = validate_project(_project(tmp_path, {"a": text}))
        assert wiring_problems(project) == []


LOOKUP_CATALOG = (
    CATALOG + "silver.shop.customers: {format: delta}\nkafka.shop.feed: {format: kafka}\n"
)


def _lookup_stream(lookups: str, transform: str = "{key: enrich, module: src.t}") -> str:
    return (
        "requires_dates: false\nnodes:\n  enrich:\n    kind: stream\n    stream:\n"
        "      input: raw.shop.events\n      output: bronze.shop.events\n"
        f"      lookups: {lookups}\n      transform: {transform}\n"
    )


class TestLookups:
    def test_a_lookup_reaches_the_transform_as_a_resolved_param(self, tmp_path):
        root = _project(
            tmp_path, {"live": _lookup_stream("{customers: silver.shop.customers}")}, LOOKUP_CATALOG
        )
        function = compile_project(validate_project(root))["nodes_config"]["enrich"]["function"]
        assert function["key"] == "enrich"
        assert function["params"]["customers"] == {
            "dataset": "silver.shop.customers",
            "format": "delta",
            "path": "${output_path}/${environment}/silver/shop/customers",
        }

    def test_it_counts_as_a_read(self, tmp_path):
        problems = _problems(
            tmp_path, {"live": _lookup_stream("{customers: silver.shop.customer}")}, LOOKUP_CATALOG
        )
        assert any("'silver.shop.customer', which is not in the catalog" in p for p in problems)

    @pytest.mark.parametrize(
        "lookups, transform, expected",
        [
            ("{customers: silver.shop.customers}", "null", "they need a transform"),
            (
                "{customers: silver.shop.customers}",
                "{key: enrich, params: {customers: 1}}",
                "'customers' is both a lookup and a transform parameter",
            ),
            ("{feed: kafka.shop.feed}", "{key: enrich}", "a kafka dataset"),
        ],
    )
    def test_misuses_are_errors(self, tmp_path, lookups, transform, expected):
        text = _lookup_stream(lookups, transform).replace("      transform: null\n", "")
        problems = _problems(tmp_path, {"live": text}, LOOKUP_CATALOG)
        assert any(expected in p for p in problems), problems

    def test_decompile_gives_the_lookup_back(self, tmp_path):
        (tmp_path / "a").mkdir()
        root = _project(
            tmp_path / "a",
            {"live": _lookup_stream("{customers: silver.shop.customers}")},
            LOOKUP_CATALOG,
        )
        problems: list = []
        tree = decompile(compile_project(validate_project(root)), "w", problems, [])
        stream = tree["pipelines"]["live"]["nodes"]["enrich"]["stream"]
        assert stream["lookups"] == {"customers": "silver.shop.customers"}
        assert "params" not in stream["transform"]

    def test_the_stream_plan_lists_it(self, tmp_path):
        from ducta.stream.plan import _lookups

        root = _project(
            tmp_path, {"live": _lookup_stream("{customers: silver.shop.customers}")}, LOOKUP_CATALOG
        )
        function = compile_project(validate_project(root))["nodes_config"]["enrich"]["function"]
        assert _lookups(function) == [
            "silver.shop.customers (delta ${output_path}/${environment}/silver/shop/customers)"
        ]


def test_read_lookup_reads_the_path_with_the_dataset_s_format():
    from unittest.mock import MagicMock

    from ducta.stream import read_lookup

    spark = MagicMock()
    read_lookup(spark, {"dataset": "d", "format": "delta", "path": "/x", "options": {"a": 1}})
    spark.read.format.assert_called_with("delta")
    spark.read.format.return_value.options.assert_called_with(a="1")
    spark.read.format.return_value.options.return_value.load.assert_called_with("/x")
    read_lookup(spark, {"dataset": "t", "table": "cat.sch.t"})
    spark.table.assert_called_with("cat.sch.t")
    with pytest.raises(ValueError, match="lookups"):
        read_lookup(spark, {"path": ""})


def test_a_lookup_written_by_a_batch_node_of_the_pipeline_is_waited_for(tmp_path):
    batch = (
        "  dims:\n    run: pipelines.shop:dims\n    inputs: {raw: bronze.shop.orders}\n"
        "    outputs: [silver.shop.customers]\n"
    )
    text = _lookup_stream("{customers: silver.shop.customers}") + batch
    nodes = compile_project(validate_project(_project(tmp_path, {"p": text}, LOOKUP_CATALOG)))[
        "nodes_config"
    ]
    assert nodes["enrich"]["dependencies"] == ["dims"]
