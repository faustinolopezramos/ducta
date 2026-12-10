"""A ``file_stream`` without a schema is a plan error, not a start failure; a stream
merge without ``dedupe_order_by`` is a warning; a file_stream reading what an
upstream node of the pipeline writes waits for that folder.

Before: ``ducta stream plan`` said nothing, and the query failed at start with
Spark's "Schema must be specified" (or PATH_NOT_FOUND for a chain).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ducta.stream.exceptions import StreamingConfigurationError
from ducta.stream.pipeline_manager import StreamingPipelineManager
from ducta.stream.plan import plan_pipeline
from ducta.stream.readers import FileStreamReader, file_stream_schema_problem

SOURCE = {"format": "file_stream", "file_format": "json", "path": "/tmp/in"}


def _context(tmp_path, **settings):
    return {"output_path": str(tmp_path), "env": "dev", "global_config": settings}


def _pipeline(*nodes):
    return {"type": "streaming", "nodes": list(nodes)}


def _node(name="n", source=None, output=None, **extra):
    return {
        "name": name,
        "input": source or SOURCE,
        "output": output or {"format": "parquet", "path": f"/tmp/{name}"},
        **extra,
    }


class TestSchema:
    def test_without_a_schema_the_plan_has_an_error_naming_where_it_goes(self, tmp_path):
        plan = plan_pipeline(_context(tmp_path), "p", _pipeline(_node()))
        assert any("needs its schema" in e and "input.schema" in e for e in plan.errors)

    def test_a_catalog_source_is_told_to_declare_it_in_the_catalog(self):
        problem = file_stream_schema_problem({**SOURCE, "dataset": "raw.events"}, {})
        assert "schema: on the catalog dataset 'raw.events'" in problem

    def test_a_schema_text_files_or_schema_inference_need_nothing(self):
        assert file_stream_schema_problem({**SOURCE, "schema": "id INT"}, {}) is None
        assert file_stream_schema_problem({**SOURCE, "file_format": "text"}, {}) is None
        inference = {"spark_config": {"spark.sql.streaming.schemaInference": "true"}}
        assert file_stream_schema_problem(SOURCE, inference) is None
        assert file_stream_schema_problem({"format": "kafka"}, {}) is None

    def test_the_reader_refuses_before_spark_is_asked(self):
        reader = FileStreamReader(SimpleNamespace(global_config={}))
        with pytest.raises(StreamingConfigurationError, match="needs its schema"):
            reader.read_stream(SOURCE)


class TestMergeDedupe:
    def _merge(self, **merge):
        return {
            "format": "delta",
            "path": "/tmp/t",
            "mode": "merge",
            "merge": {"keys": ["id"], **merge},
        }

    def test_an_append_merge_without_dedupe_is_warned(self, tmp_path):
        source = {**SOURCE, "schema": "id INT"}
        plan = plan_pipeline(
            _context(tmp_path), "p", _pipeline(_node(source=source, output=self._merge()))
        )
        assert any("merge.dedupe_order_by" in w for w in plan.warnings)

    def test_dedupe_or_an_update_aggregation_needs_no_warning(self, tmp_path):
        source = {**SOURCE, "schema": "id INT"}
        deduped = _node(source=source, output=self._merge(dedupe_order_by="ts"))
        update = _node(
            "u", source=source, output=self._merge(), streaming={"output_mode": "update"}
        )
        for node in (deduped, update):
            plan = plan_pipeline(_context(tmp_path), "p", _pipeline(node))
            assert not any("dedupe_order_by" in w for w in plan.warnings)


class TestChainedFileStream:
    def _manager(self, tmp_path):
        return StreamingPipelineManager(_context(tmp_path, streaming_health_interval_seconds=0))

    def test_a_missing_upstream_folder_is_waited_for(self, tmp_path):
        mgr = self._manager(tmp_path)
        try:
            error = RuntimeError("[PATH_NOT_FOUND] Path does not exist: /tmp/a.")
            chained = _node(dependencies=["a"])  # `after:` once compiled
            assert mgr._is_transient_start_error(chained, error)
            assert not mgr._is_transient_start_error(_node(), error)  # nothing to wait for
            assert not mgr._is_transient_start_error(chained, RuntimeError("other"))
        finally:
            mgr.shutdown()


class TestSessionSchemaInference:
    """Pre-commit review 2026-12-10: a cluster's own conf was ignored."""

    def _reader(self, conf):
        class _Conf:
            def get(self, key, default=None):
                return conf.get(key, default)

        spark = SimpleNamespace(conf=_Conf(), readStream=None)
        return FileStreamReader(SimpleNamespace(global_config={}, spark=spark))

    def test_a_session_that_infers_is_not_refused(self):
        reader = self._reader({"spark.sql.streaming.schemaInference": "true"})
        with pytest.raises(Exception) as caught:  # passes the guard, fails on the fake session
            reader.read_stream(SOURCE)
        assert "needs its schema" not in str(caught.value)

    def test_a_session_that_does_not_is_refused(self):
        reader = self._reader({})
        with pytest.raises(StreamingConfigurationError, match="needs its schema"):
            reader.read_stream(SOURCE)
