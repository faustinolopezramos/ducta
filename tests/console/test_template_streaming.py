"""The streaming scaffold has to produce a project that actually starts.

Streaming is the pipeline type whose configuration is least guessable, and it
was the one with no scaffold. Three shapes in particular are easy to get wrong
and fail late, each of them caught by writing this template against the running
engine rather than from the docs:

* the trigger is ``{type, interval}``, not Spark's ``{processingTime: ...}``;
* a transform is referenced by ``function.key``, not ``function.name``;
* ``file_stream`` takes ``file_format`` and a top-level ``schema``, with the
  path under ``options`` — a schema nested in ``options`` is passed to Spark,
  ignored, and surfaces as "Schema must be specified when creating a streaming
  source DataFrame".

These assert the shapes against the code that consumes them, so a template that
drifts from the engine fails here rather than in a user's first run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ducta.console.core import ConfigFormat
from ducta.console.templates import (
    StreamingBasicTemplate,
    TemplateFactory,
    TemplateGenerator,
    TemplateType,
)
from ducta.setting.project.loader import compile_project, validate_project
from ducta.stream.validators import StreamingValidator


@pytest.fixture
def template() -> StreamingBasicTemplate:
    return StreamingBasicTemplate("demo", ConfigFormat.YAML)


@pytest.fixture
def docs(tmp_path: Path) -> dict:
    """The engine documents the generated streaming project compiles to."""
    TemplateGenerator(tmp_path / "p").generate_project(TemplateType.STREAMING_BASIC, "demo")
    return compile_project(validate_project(tmp_path / "p", "dev"))


class TestRegisteredWithTheFactory:
    def test_it_can_be_created_by_type(self):
        created = TemplateFactory.create_template(TemplateType.STREAMING_BASIC, "demo")

        assert isinstance(created, StreamingBasicTemplate)

    def test_it_is_listed(self):
        listed = {t["type"] for t in TemplateFactory.list_available_templates()}

        assert "streaming_basic" in listed
        assert "medallion_basic" in listed, "the original template must still be offered"


class TestGeneratedConfigPassesTheRealValidator:
    """The check that matters: the engine's own validator accepts this config."""

    def test_the_pipeline_validates(self, docs):
        pipeline = dict(docs["pipelines_config"]["events_stream"])
        nodes = docs["nodes_config"]
        pipeline["nodes"] = [{**nodes[name], "name": name} for name in pipeline["nodes"]]

        StreamingValidator().validate_streaming_pipeline_config(pipeline)

    def test_every_node_validates(self, docs):
        for name, node in docs["nodes_config"].items():
            StreamingValidator().validate_streaming_node_config({**node, "name": name})


class TestShapesTheEngineActuallyReads:
    def test_trigger_uses_type_and_interval(self, docs):
        """`{processingTime: "5 seconds"}` is Spark's spelling and is rejected."""
        for node in docs["nodes_config"].values():
            trigger = node["streaming"]["trigger"]
            assert "type" in trigger
            if trigger["type"] in ("processing_time", "continuous"):
                assert trigger.get("interval"), "these trigger types require an interval"

    def test_transform_is_referenced_by_key(self, docs):
        """StreamingQueryManager._get_transform_function reads `key`: the node's
        `run: module:function`, imported with nothing registered."""
        clean = docs["nodes_config"]["clean_events"]

        assert clean["function"] == {
            "key": "pipelines.transforms:clean_events",
            "params": {"min_amount": 0.0},
        }

    def test_file_stream_puts_schema_and_format_where_the_reader_looks(self, docs):
        """FileStreamReader reads `schema`/`file_format` at the top level and
        `path` from options; a schema under options reaches Spark and is dropped."""
        for node in docs["nodes_config"].values():
            input_config = node["input"]
            if input_config.get("format") != "file_stream":
                continue
            assert input_config.get("schema"), "a stream cannot infer its schema"
            assert input_config.get("file_format")
            options = input_config.get("options") or {}
            # Inline: under options; a catalog dataset: at the top level.
            assert input_config.get("path") or options.get("path")
            assert "schema" not in options
            assert "format" not in options

    def test_no_node_sets_a_checkpoint(self, docs):
        """The default base (``<output>/<env>/streaming_checkpoints``, one folder per
        node) is right for a new project: the template used to repeat it on every node."""
        for node in docs["nodes_config"].values():
            assert not (node.get("streaming") or {}).get("checkpoint_location")

    def test_the_nodes_hand_each_other_catalog_tables(self, docs):
        """Named, so the order is deduced and nobody writes `after`."""
        ingest, clean = docs["nodes_config"]["ingest_events"], docs["nodes_config"]["clean_events"]
        assert ingest["output"]["dataset"] == "bronze.events.raw"
        assert clean["input"]["dataset"] == "bronze.events.raw"
        assert clean["output"]["dataset"] == "silver.events.clean"

    def test_ordering_is_deduced_like_batch_nodes(self, docs):
        clean = docs["nodes_config"]["clean_events"]

        assert clean["dependencies"] == ["ingest_events"]
        assert "depends_on" not in clean

    def test_nothing_needs_registering(self, docs):
        """`run:` names the function: no streaming_transform_modules, no --transforms-modules."""
        assert "streaming_transform_modules" not in docs["global_config"]


class TestGeneratedArtefacts:
    def test_the_pipeline_is_not_date_ranged(self, docs):
        assert docs["pipelines_config"]["events_stream"]["requires_dates"] is False

    def test_it_ships_the_transform_the_node_runs(self, template):
        code = template.generate_sample_code()

        assert code is not None
        assert "def clean_events(" in code
        assert "def register_transforms(" not in code

    def test_it_seeds_events_including_ones_the_transform_drops(self, template):
        """Bronze and silver must visibly differ, or the demo proves nothing."""
        assert template.SAMPLE_EVENTS
        assert any('"amount": null' in event for event in template.SAMPLE_EVENTS)

    def test_it_has_its_own_readme(self, template):
        readme = template.readme()

        assert "ducta stream run" in readme
        assert "checkpoint" in readme.lower()
