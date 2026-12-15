"""Declarative stages: compiled, refused with reasons, run on DuckDB, equal on Spark."""

from __future__ import annotations

import os

import pandas as pd
import pytest

from ducta.core.stages import (
    OPERATIONS,
    StageError,
    compile_stages,
    validate_stages,
)
from ducta.core.stages.runtime import run_on_pandas

pytest.importorskip("duckdb")

ORDERS = pd.DataFrame(
    {
        "id": [1, 2, 3, 4, 5, 5],
        "customer_id": [10, 10, 20, 30, 20, 20],
        "amount": [100.0, 50.0, None, 70.0, 30.0, 30.0],
        "status": ["paid", "paid", "void", "paid", "paid", "paid"],
        "day": ["2026-01-01", "2026-01-01", "2026-01-02", "2026-01-02", "2026-01-03", "2026-01-03"],
        "code": ["A-1", "B-2", "C-3", "D-4", "E-5", "E-5"],
    }
)
CUSTOMERS = pd.DataFrame(
    {"id": [10, 20, 40], "region": ["north", "south", "east"], "tier": ["a", "b", "c"]}
)
MORE = pd.DataFrame({"id": [9], "customer_id": [40], "amount": [5.0], "channel": ["web"]})
HISTORY = pd.DataFrame(
    {
        "id": [10, 20],
        "region": ["north", "west"],
        "tier": ["a", "b"],
        "valid_from": pd.to_datetime(["2025-01-01", "2025-01-01"]).date,
        "valid_to": [None, None],
        "is_current": [True, True],
    }
)
FRAMES = {"orders": ORDERS, "customers": CUSTOMERS, "more": MORE}

#: Every operation, with steps that exercise it (over FRAMES unless said).
CASES = {
    "select": [{"select": ["id", "amount"]}],
    "drop": [{"drop": ["code", "status"]}],
    "rename": [{"rename": {"amount": "total"}}],
    "cast": [{"cast": {"id": "text", "amount": "decimal(10,2)", "day": "date"}}],
    "filter": [{"filter": ["status = 'paid'", "amount > 40"]}],
    "derive": [{"derive": {"net": "coalesce(amount, 0) * 0.8", "big": "if(amount > 60, 'y', 'n')"}}],
    "fill_nulls": [{"fill_nulls": {"amount": 0}}],
    "join": [{"join": {"with": "customers", "on": {"customer_id": "id"}, "how": "left",
                       "columns": {"region": "customer_region"}}}],
    "lookup": [{"lookup": {"with": "customers", "on": {"customer_id": "id"}, "columns": ["tier"]}}],
    "aggregate": [{"aggregate": {"by": ["customer_id"],
                                 "measures": {"total": "sum(amount)", "n": "count(*)"}}}],
    "deduplicate": [{"deduplicate": {"keys": ["id"], "order_by": ["amount desc"]}}],
    "union": [{"union": {"with": ["more"]}}],
    "pivot": [{"pivot": {"index": ["customer_id"], "column": "status", "values": ["paid", "void"],
                         "value": "sum(amount)"}}],
    "unpivot": [{"select": ["id", "status", "code"]},
                {"unpivot": {"index": ["id"], "columns": ["status", "code"]}}],
    "window": [{"window": {"column": "running", "function": "sum(amount)",
                           "partition_by": ["customer_id"], "order_by": ["id", "day"]}}],
    "split": [{"split": {"column": "code", "separator": "-", "into": ["letter", "number"]}}],
    "merge": [{"merge": {"columns": ["status", "code"], "into": "label", "separator": "/"}}],
    "scd2": [{"select": ["customer_id", "amount"]},
             {"aggregate": {"by": ["customer_id"], "measures": {"n": "count(*)"}}},
             {"lookup": {"with": "customers", "on": {"customer_id": "id"}, "columns": ["region", "tier"]}},
             {"rename": {"customer_id": "id"}}, {"drop": ["n"]},
             {"scd2": {"current": "history", "keys": ["id"], "tracked": ["region", "tier"],
                       "effective_date": "2026-02-01"}}],
}  # fmt: skip


def _frames(op):
    return {**FRAMES, "history": HISTORY} if op == "scd2" else FRAMES


def test_every_operation_has_a_case():
    assert set(CASES) == set(OPERATIONS)


@pytest.mark.parametrize("op", OPERATIONS)
def test_every_operation_compiles_runs_and_is_said(op):
    frames = _frames(op)
    compiled = compile_stages(CASES[op], {k: list(v.columns) for k, v in frames.items()})
    assert set(compiled.sql) == {"spark", "duckdb"}
    result = run_on_pandas(CASES[op], frames)
    assert list(result.columns) == compiled.columns


def test_results_are_what_the_steps_say():
    out = (
        run_on_pandas(
            [
                {"filter": "status = 'paid'"},
                {"deduplicate": {"keys": ["id"]}},
                {
                    "lookup": {
                        "with": "customers",
                        "on": {"customer_id": "id"},
                        "columns": ["region"],
                    }
                },
                {
                    "aggregate": {
                        "by": ["region"],
                        "measures": {"total": "sum(amount)", "orders": "count(*)"},
                    }
                },
            ],
            FRAMES,
        )
        .sort_values("region")
        .reset_index(drop=True)
    )
    assert out.to_dict("records") == [
        {"region": "north", "total": 150.0, "orders": 2},
        {"region": "south", "total": 30.0, "orders": 1},
        {"region": None, "total": 70.0, "orders": 1},
    ] or out.fillna("∅").to_dict("records") == [
        {"region": "north", "total": 150.0, "orders": 2},
        {"region": "south", "total": 30.0, "orders": 1},
        {"region": "∅", "total": 70.0, "orders": 1},
    ]


def test_scd2_closes_changed_rows_and_opens_new_ones():
    out = run_on_pandas(CASES["scd2"], _frames("scd2"))
    rows = {(r["id"], r["region"], r["is_current"]) for r in out.to_dict("records")}
    # 10 unchanged: one current row. 20 moved west → south: closed and reopened. 30 is new.
    assert (10, "north", True) in rows
    assert (20, "west", False) in rows and (20, "south", True) in rows
    assert (30, None, True) in rows or any(r[0] == 30 and r[2] for r in rows)
    assert len(out) == 4


@pytest.mark.parametrize(
    "steps, message",
    [
        ([{"filter": "nope > 1"}], "'nope' is not a column"),
        ([{"filter": "amount > (SELECT 1)"}], "not allowed"),
        ([{"derive": {"x": "sum(amount)"}}], "use an 'aggregate' or 'window' step"),
        ([{"derive": {"x": "read_csv('/etc/passwd')"}}], "not allowed"),
        ([{"filter": "amount > 0; DROP TABLE x"}], "does not parse|not allowed"),
        ([{"teleport": {}}], "'teleport' is not an operation"),
        ([{"filter": "a", "derive": {}}], "a step is one operation"),
        ([{"join": {"with": "ghosts", "on": "id"}}], "'ghosts' is not an input"),
        (
            [{"aggregate": {"by": ["status"], "measures": {"n": "amount + 1"}}}],
            "a measure aggregates",
        ),
        ([{"cast": {"id": "blob"}}], "not a type"),
        ([{"rename": {"id": "1bad"}}], "not a column name"),
        (
            [{"join": {"with": "customers", "on": {"customer_id": "id"}, "columns": ["id"]}}],
            "two columns named 'id'",
        ),
        ([{"window": {"column": "r", "function": "row_number()"}}], "need 'order_by'"),
        ([{"scd2": {"current": "orders", "keys": ["id"], "tracked": ["amount"]}}], "valid_from"),
    ],
)
def test_bad_steps_are_refused_with_the_step_and_the_reason(steps, message):
    problems = validate_stages(steps, {k: list(v.columns) for k, v in FRAMES.items()})
    assert problems and pytest.importorskip("re").search(message, problems[0]), problems
    assert problems[0].startswith("step 1") or "operation" in problems[0]


def test_a_step_error_is_a_stage_error():
    with pytest.raises(StageError):
        compile_stages([{"select": ["x"]}], {"orders": ["id"]})


# ── Spark gives the same results ─────────────────────────────────────────────


@pytest.fixture(scope="module")
def spark():
    pytest.importorskip("pyspark", minversion="3.5")
    if os.environ.get("DUCTA_SKIP_SPARK_TESTS"):
        pytest.skip("Spark tests disabled")
    from pyspark.sql import SparkSession

    session = (
        SparkSession.builder.master("local[1]").appName("ducta-stages-equivalence")
        .config("spark.ui.enabled", "false").config("spark.sql.shuffle.partitions", "1")
        .config("spark.sql.session.timeZone", "UTC").getOrCreate()
    )  # fmt: skip
    yield session


def _normal(frame: pd.DataFrame) -> list:
    def cell(v):
        try:
            missing = v is None or bool(pd.isna(v))
        except (TypeError, ValueError):
            missing = False
        if missing:
            return None
        if hasattr(v, "isoformat"):
            return str(v)[:10]
        if isinstance(v, float):
            return round(v, 6)
        try:
            return round(float(v), 6) if not isinstance(v, (str, bool)) else v
        except (TypeError, ValueError):
            return str(v)

    rows = [tuple(cell(v) for v in r) for r in frame.astype(object).itertuples(index=False)]
    return sorted(rows, key=lambda r: tuple("" if v is None else str(v) for v in r))


@pytest.mark.spark
@pytest.mark.parametrize("op", OPERATIONS)
def test_spark_and_duckdb_give_the_same_rows(spark, op):
    from ducta.core.stages.runtime import run_on_spark

    frames = _frames(op)
    spark_frames = {
        k: spark.createDataFrame(v.astype(object).where(v.notna(), None)) for k, v in frames.items()
    }
    on_spark = run_on_spark(CASES[op], spark_frames).toPandas()
    on_duckdb = run_on_pandas(CASES[op], frames)
    assert list(on_spark.columns) == list(on_duckdb.columns)
    assert _normal(on_spark) == _normal(on_duckdb), op
