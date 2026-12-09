"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0

Running declarative steps on the frames a node receives:

* **Spark** DataFrames (local Spark, Databricks): the steps compiled to Spark SQL run on
  the frames' own session, each input a temporary view that is dropped afterwards;
* **pandas** DataFrames (the pandas engine, previews, intent examples): the steps
  compiled to DuckDB SQL run on an in-memory DuckDB that sees only those frames
  (``ducta[steps]``).

The node's function is :func:`run_stages`; the executor passes the steps from the
node's configuration (``stages``).
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Mapping, Optional, Sequence

from loguru import logger  # type: ignore

from ducta.core.stages.compile import compile_stages, view_name
from ducta.core.stages.errors import StageError


def _is_spark(frame: Any) -> bool:
    return hasattr(frame, "sparkSession") and hasattr(frame, "createOrReplaceTempView")


def _is_connect(frame: Any) -> bool:
    """Spark Connect (and so Databricks Connect): the client holds only the plan."""
    return type(frame).__module__.startswith("pyspark.sql.connect")


def _columns(frame: Any) -> List[str]:
    return [str(c) for c in frame.columns]


def run_on_pandas(
    steps: Sequence[Any], frames: Mapping[str, Any], main: Optional[str] = None
) -> Any:
    """*steps* over pandas *frames* (``{parameter: DataFrame}``) on an in-memory DuckDB."""
    import duckdb
    import pandas as pd

    compiled = compile_stages(
        steps, {k: _columns(v) for k, v in frames.items()}, dialects=("duckdb",), main=main
    )
    con = duckdb.connect()
    try:
        con.execute("SET enable_external_access = false")
        for name, frame in frames.items():
            con.register(
                view_name(name), frame if isinstance(frame, pd.DataFrame) else pd.DataFrame(frame)
            )
        result = con.execute(compiled.sql["duckdb"]).df()
    finally:
        con.close()
    return result[compiled.columns] if list(result.columns) != compiled.columns else result


def run_on_spark(
    steps: Sequence[Any], frames: Mapping[str, Any], main: Optional[str] = None
) -> Any:
    """*steps* over Spark *frames* on their session, as Spark SQL.

    The inputs are read through temp views with a name of their own per run. Classic
    Spark binds them when the query is parsed, so they are dropped here. Spark Connect
    looks them up by name when the result runs, so there they stay until the session
    ends: dropping them made every action fail with ``TABLE_OR_VIEW_NOT_FOUND``.
    """
    compiled = compile_stages(
        steps, {k: _columns(v) for k, v in frames.items()}, dialects=("spark",), main=main
    )
    session = next(iter(frames.values())).sparkSession
    keep_views = any(_is_connect(frame) for frame in frames.values())
    suffix = uuid.uuid4().hex[:10]
    names: Dict[str, str] = {}
    sql = compiled.sql["spark"]
    try:
        for param, frame in frames.items():
            unique = f"{view_name(param)}_{suffix}"
            frame.createOrReplaceTempView(unique)
            names[view_name(param)] = unique
        for plain, unique in names.items():
            sql = sql.replace(f"`{plain}`", f"`{unique}`")
        return session.sql(sql)
    finally:
        for unique in () if keep_views else names.values():
            try:
                session.catalog.dropTempView(unique)
            except Exception:  # noqa: BLE001 — a view already gone is fine
                pass


def run_stages(
    *,
    stages: Sequence[Any],
    inputs: Mapping[str, Any],
    node_name: str = "",
    main: Optional[str] = None,
) -> Any:
    """The node's declarative *stages* over its named *inputs*, on the engine the inputs
    come from. Mixed Spark and pandas inputs are refused."""
    if not inputs:
        raise StageError(f"Node '{node_name}': declarative steps need named inputs.")
    spark = [_is_spark(f) for f in inputs.values()]
    if any(spark) and not all(spark):
        raise StageError(f"Node '{node_name}': inputs are partly Spark, partly pandas.")
    logger.info(
        "Node '{}': {} declarative step(s) on {}",
        node_name,
        len(stages),
        "Spark" if all(spark) else "pandas",
    )
    if all(spark):
        return run_on_spark(stages, inputs, main)
    return run_on_pandas(stages, inputs, main)
