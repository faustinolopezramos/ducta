"""Compiling streaming, ML and hybrid intents into pipeline nodes.

Intents beyond batch (2026-11-26): streaming, ML features, and hybrid by composition.
"""

from __future__ import annotations

import yaml

from ducta.ai.intent.render import render, stub_module
from ducta.ai.intent.spec import intent_type_of, load_intent, parse_intent
from tests.intent.intent_kinds_support import (
    GOOD_FEATURES,
    GOOD_STREAM,
    STREAM_INTENT,
    _write,
    stream_project,  # noqa: F401 — pytest fixtures, used by name
)


def test_a_streaming_intent_compiles_into_a_stream_node_named_by_catalog(stream_project):
    from ducta.project_store.draft_validation import config_problems

    root = stream_project
    _write(root, "events_clean", GOOD_STREAM)
    doc = yaml.safe_load((root / "pipelines" / "events_clean.yaml").read_text())
    assert doc["type"] == "streaming" and doc["requires_dates"] is False
    node = doc["nodes"]["events_clean"]
    assert node["kind"] == "stream" and "run" not in node
    assert node["stream"]["input"] == "raw.shop.events"
    assert node["stream"]["lookups"] == {"customers": "silver.crm.customers"}
    assert node["stream"]["output"] == "bronze.shop.events_clean"
    assert node["stream"]["transform"] == {
        "key": "events_clean",
        "module": "pipelines.events_clean",
    }
    assert node["quality"]["gate"] == {"max_errors": 0}
    assert (
        "def register_transforms(registry)" in (root / "pipelines" / "events_clean.py").read_text()
    )
    assert config_problems(root) == []


def test_the_stub_of_a_stream_is_a_registered_transform():
    intent, _ = parse_intent("events_clean", yaml.safe_load(STREAM_INTENT))
    stub = stub_module(intent)
    assert "def events_clean(df, params):" in stub
    assert "registry.register('events_clean', events_clean)" in stub


def test_an_ml_intent_compiles_into_a_feature_node(stream_project):
    from ducta.project_store.draft_validation import config_problems

    root = stream_project
    _write(root, "store_features", GOOD_FEATURES)
    doc = yaml.safe_load((root / "pipelines" / "store_features.yaml").read_text())
    assert doc["type"] == "ml"
    assert doc["nodes"]["store_features"]["ml_stage"] == "feature_engineering"
    assert config_problems(root) == []


def test_a_batch_intent_is_written_as_before(project):
    intent, _, _ = load_intent(project, "daily_store_sales")
    text = render(project, intent)["pipelines/daily_store_sales.yaml"]
    assert "type: batch" in text and "run: pipelines.daily_store_sales:daily_store_sales" in text
    assert intent_type_of(project, "daily_store_sales") == "batch"


def test_hybrid_by_composition_orders_the_stream_after_the_table(stream_project):
    """A batch intent writes the table; a streaming intent looks it up: Ducta orders them."""
    from ducta.setting.dependency_inference import merge_pipeline_depends_on
    from ducta.setting.project.context import load_project_context

    root = stream_project
    text = STREAM_INTENT.replace("silver.crm.customers", "silver.sales_copy").replace(
        "{customer_id: c1, segment: gold}", "{customer_id: c1, segment: gold}"
    )
    (root / "intents" / "events_clean.intent.yaml").write_text(text, encoding="utf-8")
    _write(root, "events_clean", GOOD_STREAM)
    _, ctx = load_project_context(root, "dev")
    deps = merge_pipeline_depends_on(ctx.pipelines_config, ctx.nodes_config)
    assert "etl" in deps.get("events_clean", []), deps


def test_the_model_is_told_the_streams_shape(stream_project):
    from ducta.ai.intent.compile import STREAM_INTENT_PROMPT, first_message, prompt_for

    intent, _, text = load_intent(stream_project, "events_clean")
    assert prompt_for(intent) is STREAM_INTENT_PROMPT
    message = first_message(stream_project, intent, text, "pipelines/events_clean.py")
    assert "def events_clean(df, params)" in message
    assert 'read_lookup(df.sparkSession, params["customers"])' in message
    assert "`append` output mode" in message


def test_a_stream_transform_must_keep_its_signature():
    from ducta.ai.intent.compile import stream_problems

    intent, _ = parse_intent("events_clean", yaml.safe_load(STREAM_INTENT))
    assert stream_problems(GOOD_STREAM, "m.py", intent) == []
    wrong = GOOD_STREAM.replace("(df, params)", "(events, customers)")
    assert "write the signature exactly" in stream_problems(wrong, "m.py", intent)[0]


def test_an_ml_features_request_says_so(stream_project):
    from ducta.ai.intent.compile import INTENT_PROMPT, ML_NOTE, first_message, prompt_for

    intent, _, text = load_intent(stream_project, "store_features")
    assert prompt_for(intent) is INTENT_PROMPT
    assert ML_NOTE in first_message(stream_project, intent, text, "pipelines/store_features.py")
