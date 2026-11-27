"""Stream configuration accepted in every documented spelling.

Regressions for the 2026-10-24 review of ``ducta.stream``.

Each class pins one defect that was reproduced before it was fixed. Queries are
fakes (anything with ``isActive``/``stop``/``awaitTermination``), so the manager
runs without a JVM.
"""

from __future__ import annotations

import pytest

from ducta.stream.checkpoints import CheckpointManager
from ducta.stream.exceptions import StreamingError, StreamingValidationError
from ducta.stream.factories import spark_option_value
from ducta.stream.query_manager import StreamingQueryManager
from ducta.stream.readers import BaseStreamingReader
from ducta.stream.validators import StreamingValidator
from ducta.stream.writers import ConsoleStreamingWriter
from tests.stream.stream_config_support import (  # noqa: F401 — pytest fixtures, used by name
    NODE,
    context,
    manager,
)


class _Recorder:
    def __init__(self):
        self.options = []

    def option(self, key, value):
        self.options.append((key, value))
        return self


class TestStringTransform:
    def test_short_form_is_looked_up_by_key(self, context):
        qm = StreamingQueryManager(context)
        df = object()
        qm.transformation_registry.register("enrich", lambda d: d)
        # A plain object is not a DataFrame: reaching that check means the
        # string was resolved as a key (it used to fail with AttributeError).
        with pytest.raises(StreamingError, match="must return a DataFrame"):
            qm._apply_transformations(df, {"name": "n", "function": "enrich"})


class TestCloudCheckpoints:
    @pytest.mark.parametrize(
        "base", ["s3a://bucket/ckpt", "s3n://bucket/ckpt", "wasbs://c@a.blob/ckpt"]
    )
    def test_hadoop_schemes_are_kept_as_uris(self, base):
        assert CheckpointManager.is_cloud_path(base)
        assert CheckpointManager.build_checkpoint_path(base, "p", "n") == f"{base}/p/n"


class TestCheckpointInOutputOptions:
    @pytest.mark.parametrize("key", ["checkpointLocation", "checkpointlocation"])
    def test_validator_rejects_it(self, key):
        node = {**NODE, "output": {"format": "console", "options": {key: "/elsewhere"}}}
        with pytest.raises(StreamingValidationError, match="checkpointLocation"):
            StreamingValidator().validate_streaming_node_config(node)

    def test_project_schema_rejects_it(self):
        from ducta.setting.project.schema import StreamOutput

        with pytest.raises(ValueError, match="checkpointLocation"):
            StreamOutput.model_validate(
                {"format": "console", "options": {"checkpointLocation": "/elsewhere"}}
            )


class TestOptionValues:
    def test_mappings_and_lists_are_json(self):
        assert spark_option_value({"topicA": [0, 1]}) == '{"topicA": [0, 1]}'
        assert spark_option_value(True) == "true"
        assert spark_option_value(5) == "5"

    def test_reader_and_writer_send_json(self, context):
        reader = BaseStreamingReader._apply_options(None, _Recorder(), {"assign": {"t": [0]}})
        assert reader.options == [("assign", '{"t": [0]}')]
        writer = ConsoleStreamingWriter(context)._apply_options(
            _Recorder(), {"startingOffsets": {"t": {"0": -2}}}
        )
        assert writer.options == [("startingOffsets", '{"t": {"0": -2}}')]

    def test_writer_error_log_names_keys_not_values(self, context, monkeypatch):
        logged = []
        monkeypatch.setattr("ducta.stream.writers.logger.error", logged.append)

        class Broken:
            def option(self, *_):
                raise RuntimeError("py4j down")

        with pytest.raises(StreamingError):
            ConsoleStreamingWriter(context)._apply_options(
                Broken(), {"kafka.sasl.jaas.config": "password=hunter2"}
            )
        assert logged and "hunter2" not in logged[0]


class TestTransientRetrySpellings:
    @pytest.mark.parametrize(
        "node",
        [
            {"input": {"format": "delta", "path": "x"}},
            {"inputs": [{"format": "delta_stream", "path": "x"}]},
        ],
    )
    def test_alias_and_list_form_are_retried(self, manager, node):
        assert manager._is_transient_start_error(node, Exception("Path does not exist: x"))


class TestDependencySpellings:
    def test_both_keys_are_validated(self):
        nodes = [
            {**NODE, "name": "a"},
            {**NODE, "name": "b", "depends_on": ["a"], "dependencies": ["ghost"]},
        ]
        with pytest.raises(StreamingError, match="ghost"):
            StreamingValidator().validate_streaming_pipeline_config(
                {"type": "streaming", "nodes": nodes}
            )
