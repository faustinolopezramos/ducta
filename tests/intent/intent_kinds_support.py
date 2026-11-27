"""Helpers shared by the tests that came from one module: test_intent_kinds_compile.py, test_intent_kinds_scripted.py, test_intent_kinds_spec.py, test_intent_kinds_verify.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from ducta.ai.intent.render import render
from ducta.ai.intent.spec import load_intent

from .conftest import make_project

STREAM_INTENT = """\
intent: 1
type: streaming
want: >
  Valid events (amount zero or more) with the segment of their customer.
from: [raw.shop.events, silver.crm.customers]
produces: bronze.shop.events_clean
columns:
  event_id: {type: string, not_null: true}
  amount: {type: double, min: 0}
  segment: {type: string}
examples:
  - name: negative amounts are dropped and the segment is added
    given:
      raw.shop.events:
        - {event_id: e1, customer_id: c1, amount: 5.0, ts: "2026-11-20 10:00:00"}
        - {event_id: e2, customer_id: c1, amount: -1.0, ts: "2026-11-20 10:01:00"}
      silver.crm.customers:
        - {customer_id: c1, segment: gold}
    expect:
      - {event_id: e1, amount: 5.0, segment: gold}
"""


GOOD_STREAM = """\
from pyspark.sql import functions as F

from ducta.stream import read_lookup


def events_clean(df, params):
    customers = read_lookup(df.sparkSession, params["customers"])
    return (
        df.where(F.col("amount") >= 0)
        .join(customers, "customer_id", "left")
        .select("event_id", "amount", "segment")
    )
"""


#: Counts per customer: fine on a table, refused by a streaming query in append mode.
AGGREGATING_STREAM = """\
from pyspark.sql import functions as F


def events_clean(df, params):
    return df.groupBy("event_id").agg(F.sum("amount").alias("amount"), F.lit("x").alias("segment"))
"""


FEATURES_INTENT = """\
intent: 1
type: ml
want: Paid amount per store, as a model feature.
from: [raw_sales]
produces: ml.store_features
grain: [store_id]
columns:
  store_id: {type: string, not_null: true}
  paid_total: {type: double, min: 0, tolerance: 0.01}
examples:
  - name: only paid orders count
    given:
      raw_sales:
        - {order_id: o1, store_id: s1, ts: "2026-11-18 10:00:00", amount: 10.0, status: paid}
        - {order_id: o2, store_id: s1, ts: "2026-11-18 11:00:00", amount: 5.0, status: cancelled}
    expect:
      - {store_id: s1, paid_total: 10.0}
"""


GOOD_FEATURES = """\
from pyspark.sql import functions as F


def store_features(raw_sales, **kwargs):
    return (
        raw_sales.where(F.col("status") == "paid")
        .groupBy("store_id")
        .agg(F.sum("amount").cast("double").alias("paid_total"))
    )
"""


def _stream_project(root: Path) -> Path:
    make_project(root)
    with (root / "catalog" / "sources.yaml").open("a", encoding="utf-8") as f:
        f.write(
            "raw.shop.events:\n  format: json\n  path: data/events\n"
            "  schema: event_id STRING, customer_id STRING, amount DOUBLE, ts TIMESTAMP\n"
            "silver.crm.customers:\n  format: json\n  path: data/customers\n"
            "bronze.shop.events_clean:\n  format: parquet\n  path: data/out/events_clean\n"
            "ml.store_features:\n  format: parquet\n  path: data/out/store_features\n"
        )
    (root / "data" / "events").mkdir()
    (root / "data" / "events" / "a.json").write_text(
        '{"event_id":"x1","customer_id":"c1","amount":3.0,"ts":"2026-11-20 10:00:00"}\n'
        '{"event_id":"x2","customer_id":"c2","amount":-2.0,"ts":"2026-11-20 10:00:00"}\n',
        encoding="utf-8",
    )
    (root / "data" / "customers").mkdir()
    (root / "data" / "customers" / "c.json").write_text(
        '{"customer_id":"c1","segment":"gold"}\n{"customer_id":"c2","segment":"silver"}\n',
        encoding="utf-8",
    )
    (root / "intents" / "events_clean.intent.yaml").write_text(STREAM_INTENT, encoding="utf-8")
    (root / "intents" / "store_features.intent.yaml").write_text(FEATURES_INTENT, encoding="utf-8")
    return root


def _write(root: Path, name: str, code: str) -> None:
    intent, problems, _ = load_intent(root, name)
    assert intent is not None, problems
    from ducta.ai.intent.render import with_registration

    for rel, text in render(root, intent, module_source=with_registration(intent, code)).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


@pytest.fixture
def stream_project(tmp_path: Path) -> Path:
    return _stream_project(tmp_path)
