"""A small project with one intent (the mockup's daily_store_sales), for the intent tests."""

from __future__ import annotations

from pathlib import Path

import pytest

INTENT = """\
intent: 1
want: >
  Net sales per store and calendar day of the sale. A return subtracts from
  the day of its original sale. Cancelled orders do not count.
from: [raw_sales, raw_returns]
produces: gold.daily_store_sales
grain: [store_id, sale_date]
columns:
  store_id:   {type: string, not_null: true}
  sale_date:  {type: date, not_null: true}
  net_amount: {type: "decimal(12,2)", min: 0, tolerance: 0.01}
  orders:     {type: bigint, min: 0}
rules:
  freshness: {column: sale_date, max_age_hours: 100000}
  row_count: {min: 1}
examples:
  - name: a return subtracts from its sale day
    given:
      raw_sales:   [{order_id: o1, store_id: s1, ts: "2026-11-18 10:00:00", amount: 100.0, status: paid}]
      raw_returns: [{order_id: o1, ts: "2026-11-19 09:00:00", amount: 20.0}]
    expect:
      - {store_id: s1, sale_date: 2026-11-18, net_amount: 80.00, orders: 1}
  - name: cancelled orders are ignored
    given:
      raw_sales:   [{order_id: o2, store_id: s1, ts: "2026-11-18 12:00:00", amount: 50.0, status: cancelled}]
      raw_returns: []
    expect: []
"""

GOOD_CODE = """\
from pyspark.sql import functions as F


def daily_store_sales(raw_sales, raw_returns, **kwargs):
    paid = raw_sales.where(F.col("status") == "paid")
    returned = raw_returns.groupBy("order_id").agg(F.sum("amount").alias("returned"))
    net = (
        paid.join(returned, "order_id", "left")
        .withColumn("sale_date", F.to_date("ts"))
        .withColumn("net", F.col("amount") - F.coalesce(F.col("returned"), F.lit(0)))
    )
    return net.groupBy("store_id", "sale_date").agg(
        F.sum("net").cast("decimal(12,2)").alias("net_amount"),
        F.count("*").alias("orders"),
    )
"""

#: Subtracts a return on the day it was returned: the first example catches it.
WRONG_DAY_CODE = """\
from pyspark.sql import functions as F


def daily_store_sales(raw_sales, raw_returns, **kwargs):
    paid = raw_sales.where(F.col("status") == "paid").select(
        "store_id", F.to_date("ts").alias("sale_date"), F.col("amount").alias("net"),
        F.lit(1).alias("n"))
    stores = raw_sales.select("order_id", "store_id")
    rets = raw_returns.join(stores, "order_id").select(
        "store_id", F.to_date("ts").alias("sale_date"), (-F.col("amount")).alias("net"),
        F.lit(0).alias("n"))
    return paid.unionByName(rets).groupBy("store_id", "sale_date").agg(
        F.sum("net").cast("decimal(12,2)").alias("net_amount"),
        F.sum("n").cast("bigint").alias("orders"))
"""


def make_project(root: Path, *, data: bool = True) -> Path:
    (root / "ducta.yaml").write_text(
        "version: 2\nproject: shop\npaths: {input: data, output: data}\n"
        "settings:\n  mode: local\n  spark_config:\n"
        '    spark.sql.session.timeZone: UTC\n    spark.sql.shuffle.partitions: "1"\n'
        '    spark.ui.enabled: "false"\n'
        "environments:\n  dev: {}\n  prod: {}\n",
        encoding="utf-8",
    )
    (root / "catalog").mkdir()
    (root / "catalog" / "sources.yaml").write_text(
        "raw_sales:\n  format: csv\n  path: data/sales.csv\n"
        "  options: {header: true, inferSchema: true}\n"
        "raw_returns:\n  format: csv\n  path: data/returns.csv\n"
        "  options: {header: true, inferSchema: true}\n"
        "gold.daily_store_sales:\n  format: parquet\n  path: data/out/daily_store_sales\n"
        "silver.sales_copy:\n  format: parquet\n  path: data/out/sales_copy\n",
        encoding="utf-8",
    )
    (root / "pipelines").mkdir()
    # The project's code lives in pipelines/, as in `ducta init project`: an existing
    # pipeline names it, so the intent's module goes there too.
    (root / "pipelines" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pipelines" / "etl.py").write_text(
        "def copy_sales(raw_sales, **kwargs):\n    return raw_sales\n", encoding="utf-8"
    )
    (root / "pipelines" / "etl.yaml").write_text(
        "requires_dates: false\nnodes:\n  copy_sales:\n    run: pipelines.etl:copy_sales\n"
        "    inputs: {raw_sales: raw_sales}\n    outputs: [silver.sales_copy]\n",
        encoding="utf-8",
    )
    (root / "intents").mkdir()
    (root / "intents" / "daily_store_sales.intent.yaml").write_text(INTENT, encoding="utf-8")
    if data:
        (root / "data").mkdir()
        (root / "data" / "sales.csv").write_text(
            "order_id,store_id,ts,amount,status\n"
            "a1,s1,2026-11-10 10:00:00,10.5,paid\n"
            "a2,s1,2026-11-10 11:00:00,20.0,paid\n"
            "a3,s2,2026-11-11 09:00:00,7.25,cancelled\n"
            "a4,s2,2026-11-11 12:00:00,30.0,paid\n",
            encoding="utf-8",
        )
        (root / "data" / "returns.csv").write_text(
            "order_id,ts,amount\na2,2026-11-12 08:00:00,5.0\n", encoding="utf-8"
        )
    return root


def write_code(root: Path, code: str) -> None:
    """The intent's files as `compile --stub` writes them, with *code* as the module."""
    from ducta.ai.intent.render import render
    from ducta.ai.intent.spec import load_intent

    intent, problems, _ = load_intent(root, "daily_store_sales")
    assert intent is not None, problems
    for rel, text in render(root, intent, module_source=code).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return make_project(tmp_path)
