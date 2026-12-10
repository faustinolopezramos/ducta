"""Kafka messages declared, not hand-parsed: ``parse_json`` + ``on_malformed``, a
catalog kafka dataset's ``schema``, and a Kafka sink without a ``value`` column.

Before: a message that did not match ``json_schema`` was written as a row of NULLs
without a word, and ``key``/``headers`` were dropped. The same on Spark:
tests/integration/test_streaming_config_guards_live.py.
"""

from __future__ import annotations

import pytest

from ducta.setting.project.loader import compile_project, validate_project
from ducta.stream.exceptions import StreamingError
from ducta.stream.micro_batch import needs_micro_batch, quarantines_malformed
from ducta.stream.plan import plan_pipeline
from ducta.stream.readers import malformed_policy
from ducta.stream.validators import StreamingValidator
from tests.setting.test_project_wiring import CATALOG, _project, _stream

KAFKA = {
    "format": "kafka",
    "options": {"kafka.bootstrap.servers": "b:9092", "subscribe": "t"},
    "parse_json": True,
    "json_schema": "id INT, amount DOUBLE",
}


def _node(output=None, **source):
    return {
        "name": "n",
        "input": {**KAFKA, **source},
        "output": output or {"format": "parquet", "path": "/tmp/out"},
    }


class TestPolicy:
    def test_quarantine_is_the_default_for_a_parsed_source(self):
        assert malformed_policy(KAFKA) == "quarantine"
        assert malformed_policy({**KAFKA, "on_malformed": "KEEP"}) == "keep"

    def test_nothing_parses_without_parse_json_or_schema_or_kafka(self):
        assert malformed_policy({**KAFKA, "parse_json": False}) is None
        assert malformed_policy({**KAFKA, "json_schema": None}) is None
        assert malformed_policy({"format": "rate"}) is None

    def test_quarantining_writes_through_the_micro_batch_path(self):
        assert quarantines_malformed(_node()) and needs_micro_batch(_node())
        assert not needs_micro_batch(_node(on_malformed="fail"))
        assert not needs_micro_batch(_node(on_malformed="keep"))


class TestValidation:
    def test_an_unknown_policy_is_refused(self):
        with pytest.raises(StreamingError, match="on_malformed must be one of"):
            StreamingValidator().validate_streaming_node_config(_node(on_malformed="drop"))

    def test_on_malformed_belongs_to_a_kafka_source(self):
        node = {
            "name": "n",
            "input": {"format": "rate", "on_malformed": "fail"},
            "output": {"format": "console"},
        }
        with pytest.raises(StreamingError, match="applies to a kafka source"):
            StreamingValidator().validate_streaming_node_config(node)

    def test_a_kafka_sink_cannot_quarantine_and_says_how_to_go_on(self):
        to_kafka = _node(
            {"format": "kafka", "options": {"kafka.bootstrap.servers": "b", "topic": "o"}}
        )
        with pytest.raises(StreamingError, match="on_malformed: fail or keep"):
            StreamingValidator().validate_streaming_node_config(to_kafka)
        to_kafka["input"]["on_malformed"] = "keep"
        StreamingValidator().validate_streaming_node_config(to_kafka)

    def test_the_plan_shows_where_malformed_messages_go(self, tmp_path):
        context = {"output_path": str(tmp_path), "env": "dev", "global_config": {}}
        plan = plan_pipeline(context, "p", {"type": "streaming", "nodes": [_node()]})
        assert plan.nodes[0].quarantine.endswith("/dev/quarantine/p/n")


class TestCatalog:
    def test_a_kafka_dataset_with_a_schema_is_parsed(self, tmp_path):
        catalog = CATALOG + (
            "kafka.shop.feed:\n"
            "  format: kafka\n"
            '  schema: "id INT, amount DOUBLE"\n'
            "  on_malformed: fail\n"
            "  options: {kafka.bootstrap.servers: b, subscribe: feed}\n"
        )
        docs = compile_project(
            validate_project(_project(tmp_path, {"live": _stream("kafka.shop.feed")}, catalog))
        )
        source = docs["nodes_config"]["land"]["input"]
        assert source["parse_json"] is True
        assert source["json_schema"] == "id INT, amount DOUBLE"
        assert source["on_malformed"] == "fail"

    def test_a_kafka_dataset_without_one_is_read_raw(self, tmp_path):
        catalog = CATALOG + (
            "kafka.shop.feed: {format: kafka, options: {kafka.bootstrap.servers: b, subscribe: f}}\n"
        )
        docs = compile_project(
            validate_project(_project(tmp_path, {"live": _stream("kafka.shop.feed")}, catalog))
        )
        assert "parse_json" not in docs["nodes_config"]["land"]["input"]
