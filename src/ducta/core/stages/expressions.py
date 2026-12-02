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

Expressions in declarative stages: a subset of Spark SQL expressions (what a Databricks
user already writes), parsed with sqlglot, checked against an allowlist, and rendered for
the engine that runs them (``spark`` or ``duckdb``).

Allowed: column references of the current step, literals, arithmetic, comparisons,
``AND``/``OR``/``NOT``, ``IN``, ``LIKE``, ``BETWEEN``, ``IS [NOT] NULL``, ``CASE``/``IF``,
casts, and the functions in :data:`SCALAR` (and, where a step aggregates, :data:`AGGREGATE`;
in ``window`` steps, :data:`WINDOW`). Never: subqueries, tables, ``*``, statements, or any
other function.
"""

from __future__ import annotations

from typing import Any, Iterable, List, Optional, Tuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from ducta.core.stages.errors import StageError

#: A parsed expression (sqlglot's node class is named differently across versions).
Tree = Any

READ_DIALECT = "spark"
DIALECTS = ("spark", "duckdb")


def _classes(*names: str) -> Tuple[type, ...]:
    return tuple(getattr(exp, n) for n in names if isinstance(getattr(exp, n, None), type))


SCALAR = _classes(
    # null handling and conditions
    "Coalesce", "Nullif", "If", "Case", "Greatest", "Least",
    # numbers
    "Round", "Abs", "Floor", "Ceil", "Mod", "Pow", "Sqrt", "Exp", "Ln", "Log", "Sign",
    # text
    "Lower", "Upper", "Trim", "Length", "Substring", "Concat", "ConcatWs", "Replace",
    "RegexpReplace", "RegexpLike", "StrPosition", "SplitPart", "Left", "Right", "Initcap",
    "Lpad", "Rpad",
    # dates
    "CurrentDate", "CurrentTimestamp", "DateTrunc", "TimestampTrunc", "Year", "Month",
    "Quarter", "Day", "Week", "DayOfWeek", "Extract", "DateDiff", "DateAdd", "DateSub",
    "TsOrDsAdd", "MonthsBetween", "LastDay", "ToDate", "StrToDate", "StrToTime", "TimeToStr",
    "Date", "UnixToTime",
    # types
    "Cast", "TryCast",
)  # fmt: skip
AGGREGATE = _classes(
    "Sum", "Avg", "Min", "Max", "Count", "Median", "Stddev", "StddevSamp", "StddevPop",
    "Variance", "VariancePop", "CountIf", "ApproxDistinct",
)  # fmt: skip
WINDOW = _classes("RowNumber", "Rank", "DenseRank", "Lag", "Lead", "FirstValue", "LastValue",
                  "Ntile", "PercentRank", "CumeDist")  # fmt: skip

#: Types a ``cast`` step may name, and how each engine spells them.
TYPES = {
    "text": "STRING",
    "string": "STRING",
    "integer": "BIGINT",
    "bigint": "BIGINT",
    "int": "INT",
    "double": "DOUBLE",
    "decimal": "DECIMAL(18, 2)",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
    "boolean": "BOOLEAN",
}

_FORBIDDEN = _classes("Select", "Subquery", "Table", "Star", "Command", "DDL", "DML",
                      "Placeholder", "Parameter", "Lambda", "Anonymous")  # fmt: skip


def parse(text: str, where: str) -> Tree:
    """*text* as one expression, or :class:`StageError` saying why not."""
    if not isinstance(text, str) or not text.strip():
        raise StageError(f"{where}: give an expression.")
    try:
        tree = sqlglot.parse_one(text, read=READ_DIALECT)
    except ParseError as e:
        raise StageError(f"{where}: '{text}' does not parse: {str(e).splitlines()[0][:160]}") from e
    if tree is None:
        raise StageError(f"{where}: give an expression.")
    return tree


def check(
    tree: Tree,
    columns: Iterable[str],
    where: str,
    *,
    aggregate: bool = False,
    window: bool = False,
) -> Tree:
    """*tree* if every node is allowed and every column exists; :class:`StageError` otherwise."""
    known = {c.lower() for c in columns}
    allowed = SCALAR + (AGGREGATE if aggregate or window else ()) + (WINDOW if window else ())
    for node in tree.walk():
        if isinstance(node, exp.Star) and isinstance(node.parent, exp.Count):
            continue  # count(*): the one place a star means something
        if isinstance(node, _FORBIDDEN):
            name = node.name if isinstance(node, exp.Anonymous) else type(node).__name__.upper()
            raise StageError(f"{where}: {name} is not allowed in a stage expression.")
        if isinstance(node, exp.Window) and not window:
            raise StageError(f"{where}: OVER (...) belongs in a 'window' step.")
        if isinstance(node, exp.Func) and not isinstance(node, allowed + (exp.Connector,)):
            if isinstance(node, AGGREGATE):
                raise StageError(
                    f"{where}: {node.sql_name()} aggregates rows; use an 'aggregate' or "
                    "'window' step."
                )
            raise StageError(f"{where}: the function {node.sql_name()} is not allowed.")
        if isinstance(node, exp.Column):
            if node.table:
                raise StageError(f"{where}: write '{node.name}', without a table in front.")
            if node.name.lower() not in known:
                raise StageError(
                    f"{where}: '{node.name}' is not a column here "
                    f"(columns: {', '.join(sorted(columns))})."
                )
    if aggregate and not any(isinstance(n, AGGREGATE) for n in tree.walk()):
        raise StageError(f"{where}: a measure aggregates rows (sum, count, avg, min, max…).")
    return tree


def expression(
    text: str,
    columns: Iterable[str],
    where: str,
    *,
    aggregate: bool = False,
    window: bool = False,
) -> Tree:
    """Parse and check *text* (see :func:`check`)."""
    return check(parse(text, where), list(columns), where, aggregate=aggregate, window=window)


def render(tree: Tree, dialect: str) -> str:
    """*tree* in *dialect*'s SQL, every identifier quoted."""
    return str(tree.sql(dialect=dialect, identify=True))


def quote(name: str, dialect: str) -> str:
    """A column or view name, quoted for *dialect*."""
    return exp.to_identifier(name, quoted=True).sql(dialect=dialect)  # type: ignore[union-attr]


def literal(value: object, dialect: str) -> str:
    """A literal value (text, number, boolean, ``None``) in *dialect*'s SQL."""
    return exp.convert(value).sql(dialect=dialect)


def sql_type(name: str, where: str) -> str:
    """The SQL type a ``cast`` names: one of :data:`TYPES` or ``decimal(p, s)``."""
    key = str(name or "").strip().lower().replace(" ", "")
    if key in TYPES:
        return TYPES[key]
    if key.startswith("decimal(") and key.endswith(")"):
        parts = key[8:-1].split(",")
        if len(parts) == 2 and all(p.isdigit() for p in parts) and 0 < int(parts[0]) <= 38:
            return f"DECIMAL({int(parts[0])}, {int(parts[1])})"
    raise StageError(
        f"{where}: '{name}' is not a type a stage casts to "
        f"({', '.join(sorted(TYPES))} or decimal(p, s))."
    )


def columns_in(tree: Tree) -> List[str]:
    return [c.name for c in tree.find_all(exp.Column)]


def first_aggregate(tree: Tree) -> Optional[Tree]:
    return next((n for n in tree.walk() if isinstance(n, AGGREGATE)), None)
