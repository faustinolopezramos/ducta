"""Streaming intents compiled end to end with a scripted model.

Intents beyond batch (2026-11-26): streaming, ML features, and hybrid by composition.
"""

from __future__ import annotations

import pytest

from tests.intent.intent_kinds_support import (
    AGGREGATING_STREAM,
    GOOD_STREAM,
    stream_project,  # noqa: F401 — pytest fixtures, used by name
)


@pytest.mark.spark
def test_a_stream_is_compiled_with_a_scripted_model(stream_project):
    from ducta.ai.intent.compile import compile_intent
    from tests.ai.test_builder import FakeProvider

    bad = f"```python file=pipelines/events_clean.py\n{AGGREGATING_STREAM}```"
    good = f"```python file=pipelines/events_clean.py\n{GOOD_STREAM}```"
    provider = FakeProvider(bad, good)
    draft = compile_intent(stream_project, "events_clean", provider)
    assert draft.ok, draft.blocking
    assert "watermark" in provider.calls[1][-1].content
    module = draft.files["pipelines/events_clean.py"]
    assert "def register_transforms(registry)" in module


STREAM_CASE_ANSWER = """```python file=pipelines/order_events_grouped.py
from pyspark.sql import functions as F

from ducta.stream import read_lookup


def order_events_grouped(df, params):
    groups = read_lookup(df.sparkSession, params["category_groups"])
    return (
        df.where(F.col("amount") > 0)
        .join(groups, "category", "left")
        .select(
            "order_id",
            F.coalesce(F.col("group_name"), F.lit("other")).alias("group_name"),
            "amount",
        )
    )
```"""


ML_CASE_ANSWER = """```python file=pipelines/category_features.py
from pyspark.sql import functions as F


def category_features(source_data, **kwargs):
    return (
        source_data.where(F.col("amount").isNotNull())
        .groupBy("category")
        .agg(
            F.count("*").cast("bigint").alias("order_count"),
            F.avg("amount").cast("double").alias("avg_amount"),
        )
    )
```"""


@pytest.mark.spark
@pytest.mark.parametrize(
    "case_id,answer",
    [("intent-stream-enrich", STREAM_CASE_ANSWER), ("intent-ml-features", ML_CASE_ANSWER)],
)
def test_the_new_eval_cases_are_solvable(tmp_path, case_id, answer):
    import shutil

    from ducta.ai.evals import make_template, run_case, select
    from tests.ai.test_builder import FakeProvider

    (case,) = select([case_id])
    root = tmp_path / "case"
    shutil.copytree(make_template(tmp_path, case.template), root)
    result = run_case(root, case, FakeProvider(answer))
    assert result.passed, result.misses
