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

Declarative stages compiled to SQL (ADR: ducta-server 0005; Ducta owns the format).

A node's ``steps`` are a list of one-key mappings, each an operation of :data:`OPERATIONS`
applied to the result of the step before (the first applies to the node's first input):

.. code-block:: yaml

    nodes:
      daily_sales:
        inputs: {orders: sources.erp.orders, customers: sources.erp.customers}
        outputs: [gold.sales.daily]
        steps:
          - filter: "status = 'paid'"
          - derive: {net: "amount - tax"}
          - lookup: {with: customers, on: {customer_id: id}, columns: [region]}
          - aggregate: {by: [region, day], measures: {total: "sum(net)", orders: "count(*)"}}

Every step becomes one CTE of a single ``SELECT``, rendered for Spark SQL (runs on Spark
and Databricks) or DuckDB (the pandas engine, previews). Columns are tracked step by
step, so a step that names a column the data does not have is refused before anything
runs, with the step, the column and the columns that exist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from sqlglot import exp

from ducta.core.stages import expressions as ex
from ducta.core.stages.errors import StageError
from ducta.gate.sql import spark_variable_problem

#: The operations a step may be, in the order the documentation lists them.
OPERATIONS = (
    "select", "drop", "rename", "cast", "filter", "derive", "fill_nulls", "join", "lookup",
    "aggregate", "deduplicate", "union", "pivot", "unpivot", "window", "split", "merge", "scd2",
)  # fmt: skip
JOIN_TYPES = {"inner": "INNER JOIN", "left": "LEFT JOIN", "right": "RIGHT JOIN",
              "full": "FULL OUTER JOIN"}  # fmt: skip
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ORDER = re.compile(r"^\s*(?P<col>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<dir>asc|desc)?\s*$", re.I)
#: Public name (``ducta.STAGE_OPERATIONS``).
SCD2_COLUMNS = ("valid_from", "valid_to", "is_current")
#: Where a step body reads the step before; replaced by that step's name. Not text an
#: expression can produce (expressions are rendered by sqlglot, quoted).
PREV = "\u27e6prev\u27e7"


def view_name(param: str) -> str:
    """The SQL view an input is registered as."""
    return f"in_{param}"


@dataclass
class Compiled:
    """A node's steps as SQL, one statement per dialect, and what they produce."""

    sql: Dict[str, str]
    columns: List[str]
    inputs: List[str]


@dataclass
class _Ctx:
    inputs: Mapping[str, Sequence[str]]
    dialect: str
    index: int

    @property
    def where(self) -> str:
        return f"step {self.index + 1}"

    def q(self, name: str) -> str:
        return ex.quote(name, self.dialect)

    def cols(self, names: Sequence[str], alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return ", ".join(f"{prefix}{self.q(c)}" for c in names)

    def expr(self, text: str, columns: Sequence[str], **kw: Any) -> str:
        return ex.render(ex.expression(text, columns, self.where, **kw), self.dialect)

    def input_columns(self, name: Any) -> List[str]:
        if not isinstance(name, str) or name not in self.inputs:
            raise StageError(
                f"{self.where}: '{name}' is not an input of this node "
                f"(inputs: {', '.join(self.inputs)})."
            )
        return list(self.inputs[name])


Step = Tuple[str, List[str]]  # (SQL body reading from {prev}, columns it produces)


def _need(ctx: _Ctx, columns: Sequence[str], wanted: Sequence[Any], what: str = "") -> None:
    known = {c.lower() for c in columns}
    for c in wanted:
        if not isinstance(c, str) or c.lower() not in known:
            raise StageError(
                f"{ctx.where}{what}: '{c}' is not a column here (columns: {', '.join(columns)})."
            )


def _name(ctx: _Ctx, value: Any) -> str:
    if not isinstance(value, str) or not _NAME.match(value):
        raise StageError(
            f"{ctx.where}: '{value}' is not a column name a stage writes "
            "(letters, digits and _, not starting with a digit)."
        )
    return value


def _list(ctx: _Ctx, value: Any, what: str) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise StageError(f"{ctx.where}: {what} is a list of column names.")
    return list(value)


def _map(ctx: _Ctx, value: Any, what: str) -> Dict[str, Any]:
    if not isinstance(value, dict) or not value:
        raise StageError(f"{ctx.where}: {what} is a mapping.")
    return dict(value)


def _unique(ctx: _Ctx, columns: List[str]) -> List[str]:
    seen = set()
    for c in columns:
        if c.lower() in seen:
            raise StageError(f"{ctx.where}: the result would have two columns named '{c}'.")
        seen.add(c.lower())
    return columns


# ── operations ──────────────────────────────────────────────────────────────


def _select(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    wanted = _list(ctx, arg, "'select'")
    _need(ctx, cols, wanted)
    return f"SELECT {ctx.cols(wanted)} FROM {PREV}", _unique(ctx, wanted)


def _drop(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    gone = _list(ctx, arg, "'drop'")
    _need(ctx, cols, gone)
    lowered = {g.lower() for g in gone}
    kept = [c for c in cols if c.lower() not in lowered]
    if not kept:
        raise StageError(f"{ctx.where}: 'drop' would leave no columns.")
    return f"SELECT {ctx.cols(kept)} FROM {PREV}", kept


def _rename(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    mapping = _map(ctx, arg, "'rename' ({old: new})")
    _need(ctx, cols, list(mapping))
    lowered = {k.lower(): _name(ctx, v) for k, v in mapping.items()}
    out = [lowered.get(c.lower(), c) for c in cols]
    parts = [
        f"{ctx.q(c)} AS {ctx.q(n)}" if n != c else ctx.q(c) for c, n in zip(cols, out, strict=True)
    ]
    return f"SELECT {', '.join(parts)} FROM {PREV}", _unique(ctx, out)


def _cast(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    mapping = _map(ctx, arg, "'cast' ({column: type})")
    _need(ctx, cols, list(mapping))
    types = {k.lower(): ex.sql_type(v, ctx.where) for k, v in mapping.items()}
    cast = "CAST" if ctx.dialect == "spark" else "TRY_CAST"
    parts = [
        f"{cast}({ctx.q(c)} AS {types[c.lower()]}) AS {ctx.q(c)}"
        if c.lower() in types
        else ctx.q(c)
        for c in cols
    ]
    return f"SELECT {', '.join(parts)} FROM {PREV}", cols


def _filter(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    conditions = arg if isinstance(arg, list) else [arg]
    rendered = [f"({ctx.expr(c, cols)})" for c in conditions]
    return f"SELECT {ctx.cols(cols)} FROM {PREV} WHERE {' AND '.join(rendered)}", cols


def _derive(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    mapping = _map(ctx, arg, "'derive' ({column: expression})")
    rendered = {_name(ctx, k): ctx.expr(v, cols) for k, v in mapping.items()}
    lowered = {k.lower(): k for k in rendered}
    parts = [
        f"{rendered[lowered[c.lower()]]} AS {ctx.q(c)}" if c.lower() in lowered else ctx.q(c)
        for c in cols
    ]
    existing = {c.lower() for c in cols}
    new = [k for k in rendered if k.lower() not in existing]
    parts += [f"{rendered[k]} AS {ctx.q(k)}" for k in new]
    return f"SELECT {', '.join(parts)} FROM {PREV}", cols + new


def _fill_nulls(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    mapping = _map(ctx, arg, "'fill_nulls' ({column: value})")
    _need(ctx, cols, list(mapping))
    values = {k.lower(): ex.literal(v, ctx.dialect) for k, v in mapping.items()}
    parts = [
        f"COALESCE({ctx.q(c)}, {values[c.lower()]}) AS {ctx.q(c)}"
        if c.lower() in values
        else ctx.q(c)
        for c in cols
    ]
    return f"SELECT {', '.join(parts)} FROM {PREV}", cols


def _join(ctx: _Ctx, cols: List[str], arg: Any, lookup: bool = False) -> Step:
    spec = _map(ctx, arg, "'join'")
    right = ctx.input_columns(spec.get("with"))
    other = str(spec.get("with"))
    on = spec.get("on")
    if isinstance(on, (str, list)):
        pairs = {c: c for c in _list(ctx, on, "'on'")}
    else:
        pairs = {str(k): str(v) for k, v in _map(ctx, on, "'on' ({left: right})").items()}
    _need(ctx, cols, list(pairs), " (left side of 'on')")
    _need(ctx, right, list(pairs.values()), f" ('{other}' side of 'on')")
    how = str(spec.get("how", "left" if lookup else "inner")).lower()
    if how not in JOIN_TYPES or (lookup and how != "left"):
        raise StageError(f"{ctx.where}: 'how' is one of {', '.join(JOIN_TYPES)}.")
    wanted = spec.get("columns")
    keys = {v.lower() for v in pairs.values()}
    if wanted is None:
        if lookup:
            raise StageError(f"{ctx.where}: a 'lookup' names the 'columns' it brings.")
        bring = {c: c for c in right if c.lower() not in keys}
    elif isinstance(wanted, dict):
        bring = {str(k): _name(ctx, v) for k, v in wanted.items()}
    else:
        bring = {c: c for c in _list(ctx, wanted, "'columns'")}
    _need(ctx, right, list(bring), f" (columns of '{other}')")
    out = _unique(ctx, cols + list(bring.values()))
    condition = " AND ".join(f"l.{ctx.q(a)} = r.{ctx.q(b)}" for a, b in pairs.items())
    picked = ", ".join(
        f"r.{ctx.q(src)}" + (f" AS {ctx.q(dst)}" if dst != src else "")
        for src, dst in bring.items()
    )
    select = ctx.cols(cols, "l") + (f", {picked}" if picked else "")
    body = (
        f"SELECT {select} FROM {PREV} AS l {JOIN_TYPES[how]} "
        f"{ctx.q(view_name(other))} AS r ON {condition}"
    )
    return body, out


def _aggregate(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    spec = _map(ctx, arg, "'aggregate'")
    by = _list(ctx, spec.get("by"), "'by'") if spec.get("by") else []
    _need(ctx, cols, by, " ('by')")
    measures = _map(ctx, spec.get("measures"), "'measures' ({name: aggregate})")
    rendered = {_name(ctx, k): ctx.expr(v, cols, aggregate=True) for k, v in measures.items()}
    parts = [ctx.q(c) for c in by] + [f"{v} AS {ctx.q(k)}" for k, v in rendered.items()]
    group = f" GROUP BY {ctx.cols(by)}" if by else ""
    return f"SELECT {', '.join(parts)} FROM {PREV}{group}", _unique(ctx, by + list(rendered))


def _order(ctx: _Ctx, cols: List[str], value: Any) -> str:
    items = value if isinstance(value, list) else [value]
    rendered = []
    for item in items:
        m = _ORDER.match(str(item))
        if not m:
            raise StageError(f"{ctx.where}: order by 'column' or 'column desc', not '{item}'.")
        _need(ctx, cols, [m["col"]], " ('order_by')")
        rendered.append(f"{ctx.q(m['col'])} {(m['dir'] or 'asc').upper()}")
    return ", ".join(rendered)


def _deduplicate(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    spec = arg if isinstance(arg, dict) else {"keys": arg}
    keys = _list(ctx, spec.get("keys"), "'keys'")
    _need(ctx, cols, keys, " ('keys')")
    order = _order(ctx, cols, spec.get("order_by") or keys)
    rn = ctx.q("__ducta_rn")
    inner = (
        f"SELECT {ctx.cols(cols)}, ROW_NUMBER() OVER (PARTITION BY {ctx.cols(keys)} "
        f"ORDER BY {order}) AS {rn} FROM {PREV}"
    )
    return f"SELECT {ctx.cols(cols)} FROM ({inner}) AS d WHERE {rn} = 1", cols


def _union(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    spec = arg if isinstance(arg, dict) else {"with": arg}
    others = spec.get("with")
    others = [others] if isinstance(others, str) else others
    if not isinstance(others, list) or not others:
        raise StageError(f"{ctx.where}: 'union' names the inputs it stacks ('with').")
    out = list(cols)
    for other in others:
        out += [c for c in ctx.input_columns(other) if c.lower() not in {o.lower() for o in out}]

    def select(source: str, have: Sequence[str]) -> str:
        lowered = {h.lower(): h for h in have}
        parts = [
            ctx.q(lowered[c.lower()]) if c.lower() in lowered else f"NULL AS {ctx.q(c)}"
            for c in out
        ]
        return f"SELECT {', '.join(parts)} FROM {source}"

    bodies = [select(PREV, cols)] + [
        select(ctx.q(view_name(o)), ctx.input_columns(o)) for o in others
    ]
    return " UNION ALL ".join(bodies), out


def _pivot(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    spec = _map(ctx, arg, "'pivot'")
    index = _list(ctx, spec.get("index"), "'index'")
    column = str(spec.get("column"))
    _need(ctx, cols, index + [column])
    values = spec.get("values")
    if not isinstance(values, list) or not values:
        raise StageError(f"{ctx.where}: 'pivot' lists the 'values' that become columns.")
    measure = ex.expression(str(spec.get("value", "count(*)")), cols, ctx.where, aggregate=True)
    names = {v: _name(ctx, f"{spec.get('prefix', '')}{v}") for v in values}
    parts = [ctx.q(c) for c in index]
    for value in values:
        tree = measure.copy()
        agg = ex.first_aggregate(tree)
        assert agg is not None  # checked by aggregate=True
        cond = exp.EQ(this=exp.column(column, quoted=True), expression=exp.convert(value))
        arg_ = agg.this
        when = exp.Literal.number(1) if arg_ is None or isinstance(arg_, exp.Star) else arg_.copy()
        agg.set("this", exp.Case(ifs=[exp.If(this=cond, true=when)]))
        parts.append(f"{ex.render(tree, ctx.dialect)} AS {ctx.q(names[value])}")
    out = _unique(ctx, index + list(names.values()))
    return f"SELECT {', '.join(parts)} FROM {PREV} GROUP BY {ctx.cols(index)}", out


def _unpivot(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    spec = _map(ctx, arg, "'unpivot'")
    index = _list(ctx, spec.get("index"), "'index'")
    columns = _list(ctx, spec.get("columns"), "'columns'")
    _need(ctx, cols, index + columns)
    name = _name(ctx, spec.get("name", "attribute"))
    value = _name(ctx, spec.get("value", "value"))
    out = _unique(ctx, index + [name, value])
    bodies = [
        f"SELECT {ctx.cols(index)}, {ex.literal(c, ctx.dialect)} AS {ctx.q(name)}, "
        f"{ctx.q(c)} AS {ctx.q(value)} FROM {PREV}"
        for c in columns
    ]
    return " UNION ALL ".join(bodies), out


def _window(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    spec = _map(ctx, arg, "'window'")
    column = _name(ctx, spec.get("column"))
    tree = ex.expression(str(spec.get("function", "")), cols, ctx.where, window=True)
    if not any(isinstance(n, ex.WINDOW + ex.AGGREGATE) for n in tree.walk()):
        raise StageError(
            f"{ctx.where}: a 'window' function ranks or aggregates (row_number, sum…)."
        )
    partition = spec.get("partition_by") or []
    partition = _list(ctx, partition, "'partition_by'") if partition else []
    _need(ctx, cols, partition, " ('partition_by')")
    ranked = any(isinstance(n, ex.WINDOW) for n in tree.walk())
    if ranked and not spec.get("order_by"):
        raise StageError(f"{ctx.where}: ranking and lag/lead need 'order_by'.")
    over = []
    if partition:
        over.append(f"PARTITION BY {ctx.cols(partition)}")
    if spec.get("order_by"):
        over.append(f"ORDER BY {_order(ctx, cols, spec['order_by'])}")
    rendered = f"{ex.render(tree, ctx.dialect)} OVER ({' '.join(over)})"
    out = [c for c in cols if c.lower() != column.lower()] + [column]
    kept = [c for c in cols if c.lower() != column.lower()]
    return f"SELECT {ctx.cols(kept)}, {rendered} AS {ctx.q(column)} FROM {PREV}", out


def _split(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    spec = _map(ctx, arg, "'split'")
    column = str(spec.get("column"))
    _need(ctx, cols, [column])
    into = [_name(ctx, n) for n in _list(ctx, spec.get("into"), "'into'")]
    separator = spec.get("separator", ",")
    if not isinstance(separator, str) or not separator:
        raise StageError(f"{ctx.where}: 'separator' is some text, such as ',' or ' - '.")
    parts = [
        f"SPLIT_PART({ctx.q(column)}, {ex.literal(separator, ctx.dialect)}, {i}) AS {ctx.q(n)}"
        for i, n in enumerate(into, start=1)
    ]
    out = _unique(ctx, cols + into)
    return f"SELECT {ctx.cols(cols)}, {', '.join(parts)} FROM {PREV}", out


def _merge(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    spec = _map(ctx, arg, "'merge'")
    columns = _list(ctx, spec.get("columns"), "'columns'")
    _need(ctx, cols, columns)
    into = _name(ctx, spec.get("into"))
    sep = ex.literal(str(spec.get("separator", " ")), ctx.dialect)
    texts = ", ".join(
        f"CAST({ctx.q(c)} AS STRING)" if ctx.dialect == "spark" else f"CAST({ctx.q(c)} AS VARCHAR)"
        for c in columns
    )
    out = _unique(ctx, cols + [into])
    return f"SELECT {ctx.cols(cols)}, CONCAT_WS({sep}, {texts}) AS {ctx.q(into)} FROM {PREV}", out


def _scd2(ctx: _Ctx, cols: List[str], arg: Any) -> Step:
    """Type-2 history: the snapshot (this step's data) against the current history (an
    input): changed or new keys close their current row and open a new one."""
    spec = _map(ctx, arg, "'scd2'")
    history = ctx.input_columns(spec.get("current"))
    history_name = str(spec.get("current"))
    keys = _list(ctx, spec.get("keys"), "'keys'")
    tracked = _list(ctx, spec.get("tracked"), "'tracked'")
    _need(ctx, cols, keys + tracked)
    _need(ctx, history, cols + list(SCD2_COLUMNS), f" (columns of '{history_name}')")
    date = spec.get("effective_date")
    if date is None:
        effective = "CURRENT_DATE"
    elif isinstance(date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        effective = f"CAST({ex.literal(date, ctx.dialect)} AS DATE)"
    else:
        raise StageError(f"{ctx.where}: 'effective_date' is a date (YYYY-MM-DD) or left out.")
    q = ctx.q
    hist = q(view_name(history_name))
    key_eq = " AND ".join(f"s.{q(k)} = h.{q(k)}" for k in keys)
    differs = " OR ".join(f"s.{q(t)} IS DISTINCT FROM h.{q(t)}" for t in tracked)
    changed = (
        f"SELECT s.* FROM {PREV} AS s LEFT JOIN (SELECT * FROM {hist} WHERE {q('is_current')}) AS h "
        f"ON {key_eq} WHERE h.{q(keys[0])} IS NULL OR {differs}"
    )
    c_eq = " AND ".join(f"c.{q(k)} = h.{q(k)}" for k in keys)
    closing = f"h.{q('is_current')} AND c.{q(keys[0])} IS NOT NULL"
    kept = (
        f"SELECT {ctx.cols(cols, 'h')}, h.{q('valid_from')}, "
        f"CASE WHEN {closing} THEN {effective} ELSE h.{q('valid_to')} END AS {q('valid_to')}, "
        f"CASE WHEN {closing} THEN FALSE ELSE h.{q('is_current')} END AS {q('is_current')} "
        f"FROM {hist} AS h LEFT JOIN ({changed}) AS c ON {c_eq}"
    )
    opened = (
        f"SELECT {ctx.cols(cols, 'n')}, {effective} AS {q('valid_from')}, "
        f"CAST(NULL AS DATE) AS {q('valid_to')}, TRUE AS {q('is_current')} FROM ({changed}) AS n"
    )
    return f"{kept} UNION ALL {opened}", cols + list(SCD2_COLUMNS)


_COMPILERS: Dict[str, Callable[..., Step]] = {
    "select": _select, "drop": _drop, "rename": _rename, "cast": _cast, "filter": _filter,
    "derive": _derive, "fill_nulls": _fill_nulls, "join": _join,
    "lookup": lambda ctx, cols, arg: _join(ctx, cols, arg, lookup=True),
    "aggregate": _aggregate, "deduplicate": _deduplicate, "union": _union, "pivot": _pivot,
    "unpivot": _unpivot, "window": _window, "split": _split, "merge": _merge, "scd2": _scd2,
}  # fmt: skip


def operation(step: Any, index: int) -> Tuple[str, Any]:
    """``(operation, argument)`` of one step, or :class:`StageError`."""
    if not isinstance(step, dict) or len(step) != 1:
        raise StageError(
            f"step {index + 1}: a step is one operation, such as `filter: \"amount > 0\"` "
            f"({', '.join(OPERATIONS)})."
        )
    ((op, arg),) = step.items()
    if op not in _COMPILERS:
        raise StageError(f"step {index + 1}: '{op}' is not an operation ({', '.join(OPERATIONS)}).")
    return str(op), arg


def compile_stages(
    steps: Sequence[Any],
    inputs: Mapping[str, Sequence[str]],
    dialects: Sequence[str] = ex.DIALECTS,
    main: Optional[str] = None,
) -> Compiled:
    """*steps* over *inputs* (``{parameter: its columns}``, the first is the main one
    unless *main* names another), as one SQL statement per dialect.

    Raises :class:`StageError` naming the first step that cannot run, and why.
    """
    if not inputs:
        raise StageError("Declarative steps need at least one input.")
    if not isinstance(steps, (list, tuple)):
        raise StageError("'steps' is a list of operations.")
    first = main or next(iter(inputs))
    if first not in inputs:
        raise StageError(f"'{first}' is not an input of this node.")
    out: Dict[str, str] = {}
    columns: List[str] = list(inputs[first])
    for dialect in dialects:
        if dialect not in ex.DIALECTS:
            raise StageError(f"Unknown dialect '{dialect}'.")
        columns = list(inputs[first])
        ctes: List[str] = []
        prev = ex.quote(view_name(first), dialect)
        for i, step in enumerate(steps):
            op, arg = operation(step, i)
            ctx = _Ctx(inputs=inputs, dialect=dialect, index=i)
            body, columns = _COMPILERS[op](ctx, columns, arg)
            problem = spark_variable_problem(body)
            if problem:
                raise StageError(f"{ctx.where}: {problem}.")
            name = ex.quote(f"s{i + 1}", dialect)
            ctes.append(f"{name} AS ({body.replace(PREV, prev)})")
            prev = name
        final = f"SELECT * FROM {prev}"
        out[dialect] = (f"WITH {', '.join(ctes)} " if ctes else "") + final
    return Compiled(sql=out, columns=columns, inputs=list(inputs))


def validate_stages(steps: Sequence[Any], inputs: Mapping[str, Sequence[str]]) -> List[str]:
    """The problems of *steps* over *inputs* (empty when they compile)."""
    try:
        compile_stages(steps, inputs, dialects=("duckdb",))
    except StageError as e:
        return [e.message]
    return []


STAGE_OPERATIONS = OPERATIONS
