"""The format notes a stream or ML draft gets, and what a stream fix may edit.

AI adoption in pipeline configuration (2026-11-25).

A draft is judged by what ``ducta check`` would say, a fix may correct the
catalog entry of what its pipeline writes, the warnings a draft adds reach the
model, and ``ducta ai quality`` writes the checks where they already live.
"""

import re  # noqa: E402
from pathlib import Path

import pytest

from ducta.ai.builder import fix, fix_scope
from ducta.ai.format_notes import ML_NOTES, STREAM_NOTES, notes_for, pipeline_type  # noqa: E402
from ducta.ai.loop import validate_files
from ducta.project_store.draft_validation import config_problems  # noqa: E402
from tests.ai.test_builder import FakeProvider


def _yaml_blocks(text: str):
    return re.findall(r"```yaml\n(.*?)```", text, re.S)


def _base(tmp_path: Path, catalog: str) -> Path:
    (tmp_path / "ducta.yaml").write_text("version: 2\nproject: p\npaths: {input: d, output: d}\n")
    (tmp_path / "catalog.yaml").write_text(catalog)
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "pipelines" / "__init__.py").write_text("")
    return tmp_path


STREAM_CATALOG = (
    "raw.shop.events: {format: json, path: d/events, schema: 'customer_id STRING, amount DOUBLE'}\n"
    "bronze.shop.events: {format: parquet, path: d/bronze_events}\n"
    "silver.crm.customers: {format: parquet, path: d/customers}\n"
)


def test_the_stream_notes_validate_in_a_real_project(tmp_path):
    root = _base(tmp_path, STREAM_CATALOG)
    (node,) = _yaml_blocks(STREAM_NOTES)
    (root / "pipelines" / "events.yaml").write_text("requires_dates: false\nnodes:\n" + node)
    (root / "pipelines" / "transforms.py").write_text(
        re.search(r"```python\n(.*?)```", STREAM_NOTES, re.S).group(1)
    )
    assert config_problems(root) == []
    assert not [p for p in validate_files(root, {}) if p["severity"] == "error"]


def test_the_ml_notes_validate_in_a_real_project(tmp_path):
    root = _base(
        tmp_path,
        "ml.churn.features: {format: parquet, path: d/features}\n"
        "ml.churn.metrics: {format: parquet, path: d/metrics}\n",
    )
    (pipeline,) = _yaml_blocks(ML_NOTES)
    (root / "pipelines" / "ml.churn.yaml").write_text("requires_dates: false\n" + pipeline)
    (root / "pipelines" / "model.py").write_text(
        re.search(r"```python\n(.*?)```", ML_NOTES, re.S).group(1).replace("...", "return df")
    )
    assert config_problems(root) == []
    assert not [p for p in validate_files(root, {}) if p["severity"] == "error"]


@pytest.mark.parametrize(
    "text,kind",
    [
        ("nodes: {a: {run: m:f}}", "batch"),
        ("nodes: {a: {kind: stream, stream: {}}}", "streaming"),
        ("nodes: {a: {kind: stream, stream: {}}, b: {run: m:f}}", "hybrid"),
        ("nodes: {a: {run: m:f, ml_stage: training}}", "ml"),
        ("type: ml\nnodes: {a: {run: m:f}}", "ml"),
    ],
)
def test_the_pipeline_type_is_deduced_as_the_loader_does(text, kind):
    assert pipeline_type(text) == kind
    assert bool(notes_for(text)) == (kind != "batch")


def test_a_fix_of_a_stream_pipeline_gets_its_notes_and_may_edit_its_transforms(tmp_path):
    root = _base(tmp_path, STREAM_CATALOG)
    (root / "pipelines" / "events.yaml").write_text(
        "requires_dates: false\nnodes:\n  land:\n    kind: stream\n    stream:\n"
        "      input: raw.shop.events\n      transform: {key: clean, module: pipelines.transforms}\n"
        "      output: bronze.shop.events\n"
    )
    (root / "pipelines" / "transforms.py").write_text(
        "def clean(df, params):\n    return df\n\ndef register_transforms(r):\n"
        "    r.register('clean', clean)\n"
    )
    scope = fix_scope(root, "events")
    assert "pipelines/transforms.py" in scope.editable
    provider = FakeProvider("nothing")
    fix(root, "events", provider, note="drop negative amounts", max_attempts=1)
    assert "# Stream nodes (this pipeline has them)" in provider.calls[0][-1].content
