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
"""

import importlib
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Callable, ClassVar, Dict, FrozenSet, List, Optional, Tuple

from loguru import logger  # type: ignore

# --- REGISTRY ---
QUALITY_CHECKS_REGISTRY: Dict[str, type] = {}

#: Keys every check entry accepts, whatever the check. `enabled` and `type` are
#: read by the engine when it resolves the entry; `severity` overrides the
#: class's own severity for this node.
COMMON_CHECK_PARAMS: FrozenSet[str] = frozenset({"enabled", "type", "severity"})


def register_check(name: str) -> Callable:
    """Decorator to auto-register a quality check class under *name*."""

    def wrapper(cls: type) -> type:
        existing = QUALITY_CHECKS_REGISTRY.get(name)
        if existing is not None and existing is not cls:
            logger.warning(
                "Quality check '{}' is already registered to {}.{} — {}.{} is replacing it",
                name,
                existing.__module__,
                existing.__qualname__,
                cls.__module__,
                cls.__qualname__,
            )
        QUALITY_CHECKS_REGISTRY[name] = cls
        return cls

    return wrapper


def load_quality_extensions(module_paths: List[str]) -> List[str]:
    """Import user-defined modules that register custom quality checks."""
    newly_registered: List[str] = []

    for module_path in module_paths:
        before = set(QUALITY_CHECKS_REGISTRY.keys())
        try:
            importlib.import_module(module_path)
            added = set(QUALITY_CHECKS_REGISTRY.keys()) - before
            for check_name in added:
                logger.info(
                    "Loaded custom quality check '{}' from '{}'",
                    check_name,
                    module_path,
                )
            newly_registered.extend(sorted(added))
        except ImportError as exc:
            raise QualityConfigError(
                f"Cannot import quality extension module '{module_path}': {exc}.  "
                "Ensure the module path is correct and the Python path is configured."
            ) from exc
        except Exception as exc:
            raise QualityConfigError(
                f"Error loading quality extension module '{module_path}': {exc}"
            ) from exc

    return newly_registered


class QualityError(Exception):
    pass


class QualityEngineError(QualityError):
    def __init__(self, message: str, engine_type: Optional[str] = None) -> None:
        self.message = message
        self.engine_type = engine_type
        super().__init__(message)

    def to_dict(self) -> dict:
        return {
            "error": "QualityEngineError",
            "message": self.message,
            "engine_type": self.engine_type,
        }


class QualityConfigError(QualityError):
    pass


class QualityCheckError(QualityError):
    def __init__(
        self,
        check_name: str,
        message: str,
        node_name: Optional[str] = None,
        severity: Optional[str] = None,
    ) -> None:
        self.check_name = check_name
        self.message = message
        self.node_name = node_name
        self.severity = severity
        super().__init__(
            f"Check '{check_name}' failed: {message}"
            + (f" (node: {node_name})" if node_name else "")
        )


class QualityChecksFailed(QualityError):
    """Error-severity checks failed for *dataset_name*: ``results`` holds every check
    result, ``report`` the full ``QualityReport`` when there is one."""

    def __init__(
        self,
        results: list,
        dataset_name: str,
        run_id: Optional[str] = None,
        report: Any = None,
    ) -> None:
        self.results = results
        self.dataset_name = dataset_name
        self.run_id = run_id
        #: The full report, so whoever catches this can show every check, not a count.
        self.report = report
        super().__init__(
            f"Quality checks failed for '{dataset_name}': {self.errors_count} errors, {self.warnings_count} warnings"
            + (f" (run_id: {run_id})" if run_id else "")
        )

    @property
    def errors_count(self) -> int:
        return sum(1 for r in self.results if not r.passed and r.severity == CheckSeverity.ERROR)

    @property
    def warnings_count(self) -> int:
        return sum(1 for r in self.results if not r.passed and r.severity == CheckSeverity.WARNING)

    def to_dict(self) -> dict:
        return {
            "error": "QualityChecksFailed",
            "dataset_name": self.dataset_name,
            "run_id": self.run_id,
            "errors_count": self.errors_count,
            "warnings_count": self.warnings_count,
            "results": [r.to_dict() if hasattr(r, "to_dict") else r for r in self.results],
        }


class QualityGateBlocked(QualityError):
    def __init__(
        self,
        gate_result: Any,
        dataset_name: str,
        run_id: Optional[str] = None,
        report: Any = None,
    ) -> None:
        self.gate_result = gate_result
        self.dataset_name = dataset_name
        self.run_id = run_id
        #: The report the gate judged: a blocked run shows which checks failed and why.
        self.report = report
        self.skip_retry: bool = True
        triggered = getattr(gate_result, "triggered_rules", [])
        super().__init__(
            f"Quality gate '{getattr(gate_result, 'gate_name', 'gate')}' blocked dataset '{dataset_name}': "
            + ("; ".join(triggered) if triggered else "no detail")
            + (f" (run_id: {run_id})" if run_id else "")
        )

    def to_dict(self) -> dict:
        return {
            "error": "QualityGateBlocked",
            "dataset_name": self.dataset_name,
            "run_id": self.run_id,
            "gate_result": (
                self.gate_result.to_dict()
                if hasattr(self.gate_result, "to_dict")
                else self.gate_result
            ),
        }


def _none_if_nan(value: Any) -> Optional[float]:
    """*value* as a float, or ``None`` for a missing one (``None``/``NaN``/``NaT``)."""
    if value is None:
        return None
    number = float(value)
    return None if number != number else number


class NonNumericColumn(ValueError):
    """A column a numeric check measures holds values that are not numbers."""

    def __init__(self, column: str, bad_count: int, example: Any, dtype: str):
        self.column, self.bad_count, self.example, self.dtype = column, bad_count, example, dtype
        if example is None:
            text = f"Column '{column}' is not numeric (type {dtype})"
        else:
            text = (
                f"Column '{column}' is not numeric: {bad_count} value(s) are not numbers "
                f"(like {str(example)[:40]!r})"
            )
        super().__init__(text)


#: Spark types whose min/max is a number.
_SPARK_NUMERIC_TYPES = ("tinyint", "smallint", "int", "bigint", "float", "double")


class DFAdapter:
    """One frame seen the same way on pandas and Spark.

    On Spark every measurement is an action that re-reads the frame, so the adapter
    remembers what it measured: ``count`` and ``get_schema`` once, and
    :meth:`prefetch` computes the row count, null counts and min/max/mean/std of many
    columns in one job. The methods below answer from that cache when it holds the
    answer and measure as before when it does not. The frame must not change under
    the adapter (it never does: a check reads, it does not write).
    """

    def __init__(self, df: Any) -> None:
        self.df = df
        self.engine = self._detect_engine()
        self._count: Optional[int] = None
        self._schema: Optional[Dict[str, str]] = None
        self._nulls: Dict[str, int] = {}
        self._extremes: Dict[str, Tuple[Any, Any]] = {}
        self._moments: Dict[str, Tuple[Optional[float], Optional[float]]] = {}

    def prefetch(
        self,
        null_columns: Optional[List[str]] = None,
        minmax_columns: Optional[List[str]] = None,
        moment_columns: Optional[List[str]] = None,
    ) -> None:
        """Measure, in one Spark job, what the checks about to run will ask for.

        The row count always; null counts of *null_columns*; min/max of
        *minmax_columns* (numbers, dates, timestamps); mean and standard deviation of
        *moment_columns* (numbers). A column that is not in the frame, or whose type
        does not fit, is left out: its check measures (and reports) it as before. On
        pandas only the count is kept: the rest is already in memory.
        """
        if self.engine != "spark":
            self.count()
            return
        nulls, extremes, moments = self._not_yet_measured(
            null_columns or [], minmax_columns or [], moment_columns or []
        )
        F = self._spark()
        exprs = [] if self._count is not None else [F.count(F.lit(1)).alias("_rows")]
        for i, column in enumerate(nulls):
            missing = F.isnull(F.col(column))
            if self._is_spark_floating(column):
                missing = missing | F.isnan(F.col(column))
            exprs.append(F.sum(F.when(missing, 1).otherwise(0)).alias(f"_n{i}"))
        for i, column in enumerate(extremes):
            values = self._without_nan(column)
            exprs += [F.min(values).alias(f"_lo{i}"), F.max(values).alias(f"_hi{i}")]
        for i, column in enumerate(moments):
            values = self._without_nan(column)
            exprs += [F.avg(values).alias(f"_m{i}"), F.stddev(values).alias(f"_s{i}")]
        if not exprs:
            return
        try:
            row = self.df.select(*exprs).collect()[0]
        except Exception as e:  # noqa: BLE001 — an optimization: the checks measure on their own
            logger.debug("Quality prefetch failed, the checks measure one by one: {}", e)
            return
        if self._count is None:
            self._count = int(row["_rows"])
        for i, column in enumerate(nulls):
            self._nulls[column] = int(row[f"_n{i}"] or 0)
        for i, column in enumerate(extremes):
            self._extremes[column] = (row[f"_lo{i}"], row[f"_hi{i}"])
        for i, column in enumerate(moments):
            self._moments[column] = (row[f"_m{i}"], row[f"_s{i}"])

    def _not_yet_measured(
        self, null_columns: List[str], minmax_columns: List[str], moment_columns: List[str]
    ) -> Tuple[List[str], List[str], List[str]]:
        """The columns of each kind that exist, fit the measure and are not cached yet."""
        types = dict(self.df.dtypes)

        def numeric(column: str) -> bool:
            dtype = types.get(column, "")
            return dtype in _SPARK_NUMERIC_TYPES or dtype.startswith("decimal")

        def orderable(column: str) -> bool:
            return numeric(column) or types.get(column) in ("date", "timestamp", "timestamp_ntz")

        def pick(
            columns: List[str], fits: Callable[[str], bool], done: Dict[str, Any]
        ) -> List[str]:
            return [c for c in dict.fromkeys(columns) if fits(c) and c not in done]

        return (
            pick(null_columns, lambda c: c in types, self._nulls),
            pick(minmax_columns, orderable, self._extremes),
            pick(moment_columns, numeric, self._moments),
        )

    def is_numeric(self, column: str) -> bool:
        """Whether *column* holds numbers by type (booleans are numbers on pandas)."""
        if self.engine == "spark":
            dtype = dict(self.df.dtypes).get(column, "")
            return dtype in _SPARK_NUMERIC_TYPES or dtype.startswith("decimal")
        import pandas as pd

        return bool(pd.api.types.is_numeric_dtype(self.df[column]))

    def _without_nan(self, column: str) -> Any:
        """*column* with NaN as null: Spark orders NaN above every number and averages it
        into NaN, where pandas leaves it out."""
        F = self._spark()
        values = F.col(column)
        if self._is_spark_floating(column):
            values = F.when(~F.isnan(values), values)
        return values

    def _detect_engine(self) -> str:
        mod = type(self.df).__module__
        if "pyspark" in mod:
            return "spark"
        if "pandas" in mod:
            return "pandas"
        if hasattr(self.df, "rdd"):
            return "spark"
        if hasattr(self.df, "iloc"):
            return "pandas"
        raise QualityEngineError(
            f"Unsupported DataFrame type: {type(self.df)}", engine_type="unknown"
        )

    def _spark(self):
        from pyspark.sql import functions as f  # type: ignore

        return f

    def count(self) -> int:
        if self._count is None:
            self._count = int(self.df.count()) if self.engine == "spark" else len(self.df)
        return self._count

    def get_columns(self) -> List[str]:
        return self.df.columns if self.engine == "spark" else list(self.df.columns)

    def get_schema(self) -> Dict[str, str]:
        """Return {column_name: type_as_string}, comparable across pandas/Spark."""
        if self._schema is None:
            if self.engine == "spark":
                self._schema = {field.name: str(field.dataType) for field in self.df.schema.fields}
            else:
                self._schema = {col: str(dtype) for col, dtype in self.df.dtypes.items()}
        return dict(self._schema)

    def null_count(self, column: str) -> int:
        if column in self._nulls:
            return self._nulls[column]
        if self.engine == "spark":
            F = self._spark()

            if self._is_spark_floating(column):
                return int(self.df.filter(F.isnull(column) | F.isnan(column)).count())
            return int(self.df.filter(F.isnull(column)).count())
        return int(self.df[column].isna().sum())

    def null_counts(self, columns: List[str]) -> Dict[str, int]:
        """Nulls (and NaN, for floating columns) per column, in one pass over the data.

        ``null_count`` per column cost Spark two jobs each: 30 columns were 62 jobs.
        """
        if not columns:
            return {}
        if all(column in self._nulls for column in columns):
            return {column: self._nulls[column] for column in columns}
        if self.engine == "spark":
            F = self._spark()
            exprs = []
            for i, column in enumerate(columns):
                missing = F.isnull(F.col(column))
                if self._is_spark_floating(column):
                    missing = missing | F.isnan(F.col(column))
                exprs.append(F.sum(F.when(missing, 1).otherwise(0)).alias(f"_n{i}"))
            row = self.df.select(*exprs).collect()[0]
            self._nulls.update({column: int(row[i] or 0) for i, column in enumerate(columns)})
            return {column: self._nulls[column] for column in columns}
        counts = self.df[columns].isna().sum()
        return {column: int(counts[column]) for column in columns}

    def _is_spark_floating(self, column: str) -> bool:
        return dict(self.df.dtypes).get(column) in ("double", "float")

    def min_max(self, column: str) -> Tuple[Optional[float], Optional[float]]:
        if column in self._extremes:
            return self._extremes[column]
        if self.engine == "spark":
            F = self._spark()
            # Spark orders NaN above every number, so one NaN made max() NaN, and
            # `NaN > max` is False: a 1e9 next to a NaN passed `range`. NaN is left
            # out, as pandas leaves it out (null_count counts it as missing).
            values = self._without_nan(column)
            r = self.df.select(F.min(values), F.max(values)).collect()[0]
            self._extremes[column] = (r[0], r[1])
            return r[0], r[1]
        import pandas as pd

        min_val = self.df[column].min()
        max_val = self.df[column].max()
        if pd.isna(min_val):
            min_val = None
        if pd.isna(max_val):
            max_val = None
        if min_val is None or max_val is None:
            return min_val, max_val
        try:
            return float(min_val), float(max_val)
        except (ValueError, TypeError):
            # If column is not numeric (e.g., Timestamp, string), return as-is for comparison
            return min_val, max_val

    def numeric_min_max(self, column: str) -> Tuple[Optional[float], Optional[float]]:
        """``(min, max)`` of *column* as numbers, ``(None, None)`` when it has none.

        Numbers stored as text (``"100"``, as JSON APIs and CSV-as-string send them)
        are measured as numbers: ``min_max`` compared them as text, so ``"100"`` sat
        below ``"7"`` and a 100 passed ``max: 50`` on pandas, while Spark raised.
        A column with any value that is not a number raises :class:`NonNumericColumn`,
        with the same message on both engines.
        """
        if self.engine == "spark":
            return self._spark_numeric_min_max(column)
        import pandas as pd

        series = self.df[column]
        if pd.api.types.is_bool_dtype(series) or not (
            pd.api.types.is_numeric_dtype(series)
            or pd.api.types.is_object_dtype(series)
            or pd.api.types.is_string_dtype(series)
        ):
            raise NonNumericColumn(column, 0, None, str(series.dtype))
        if not pd.api.types.is_numeric_dtype(series):
            present = series[series.notna()]
            if present.map(lambda v: isinstance(v, bool)).any():
                raise NonNumericColumn(column, 0, None, str(series.dtype))
            numbers = pd.to_numeric(present, errors="coerce")
            bad = present[numbers.isna()]
            if len(bad):
                raise NonNumericColumn(column, len(bad), bad.iloc[0], str(series.dtype))
            series = numbers
        low, high = series.min(), series.max()
        if pd.isna(low) or pd.isna(high):
            return None, None
        return float(low), float(high)

    def _spark_numeric_min_max(self, column: str) -> Tuple[Optional[float], Optional[float]]:
        F = self._spark()
        dtype = dict(self.df.dtypes).get(column, "")
        values = F.col(column)
        if dtype == "string":
            # try_cast: under ANSI mode (Spark 4's default) cast() raises on "abc".
            quoted = column.replace("`", "``")
            as_number = F.expr(f"try_cast(`{quoted}` AS DOUBLE)")
            row = self.df.select(
                F.min(as_number),
                F.max(as_number),
                F.sum(F.when(values.isNotNull() & as_number.isNull(), 1).otherwise(0)),
                F.first(F.when(values.isNotNull() & as_number.isNull(), values), ignorenulls=True),
            ).collect()[0]
            if row[2]:
                raise NonNumericColumn(column, int(row[2]), row[3], dtype)
            low, high = row[0], row[1]
        elif dtype in _SPARK_NUMERIC_TYPES or dtype.startswith("decimal"):
            low, high = self.min_max(column)
        else:
            raise NonNumericColumn(column, 0, None, dtype)
        if low is None or high is None:
            return None, None
        return float(low), float(high)

    def percentile(self, column: str, percentile: float) -> Optional[float]:
        if self.engine == "spark":
            F = self._spark()
            r = self.df.select(F.percentile_approx(column, percentile / 100.0)).collect()[0][0]
            return float(r) if r is not None else None
        return _none_if_nan(self.df[column].quantile(percentile / 100.0))

    def mean_std(self, column: str) -> Tuple[Optional[float], Optional[float]]:
        """Mean and standard deviation, ``None`` when there is nothing to measure.

        Spark answers ``None`` for a column with no values; pandas answered ``NaN``,
        and a NaN z-score is never above its threshold: a column gone entirely null
        passed ``anomaly_detection``.
        """
        if column in self._moments:
            return self._moments[column]
        if self.engine == "spark":
            F = self._spark()
            values = self._without_nan(column)
            r = self.df.select(F.avg(values), F.stddev(values)).collect()[0]
            self._moments[column] = (r[0], r[1])
            return r[0], r[1]
        return _none_if_nan(self.df[column].mean()), _none_if_nan(self.df[column].std())

    def column_metrics(self, columns: List[str]) -> Dict[str, Dict[str, Optional[float]]]:
        """``{column: {"mean", "null_rate"}}`` for the *columns* in the frame.

        The figures one run contributes to a column's history (``anomaly_detection``
        compares a run with that series). ``mean`` is ``None`` for a column that is
        not a number or has no values; ``null_rate`` is ``None`` on no rows. Read from
        what :meth:`prefetch` measured when it did.
        """
        present = [c for c in dict.fromkeys(columns) if c in self.get_columns()]
        rows = self.count()
        nulls = self.null_counts(present)
        metrics: Dict[str, Dict[str, Optional[float]]] = {}
        for column in present:
            try:
                mean, _std = self.mean_std(column)
                mean = float(mean) if mean is not None else None
            except Exception:  # noqa: BLE001 — a text column has no mean
                mean = None
            metrics[column] = {
                "mean": _none_if_nan(mean),
                "null_rate": (nulls[column] / rows) if rows else None,
            }
        return metrics

    def distinct_values(self, column: str, limit: Optional[int] = 1000) -> List[Any]:
        if self.engine == "spark":
            q = self.df.select(column).distinct()
            vals = q.limit(limit).collect() if limit is not None else q.collect()
            return [r[0] for r in vals]
        vals = self.df[column].unique()
        return list(vals[:limit] if limit is not None else vals)

    def value_counts(self, column: str, topk: int = 100) -> dict:
        if self.engine == "spark":
            F = self._spark()
            rows = (
                self.df.groupBy(column)
                .agg(F.count("*").alias("cnt"))
                .orderBy(F.col("cnt").desc())
                .limit(topk)
                .collect()
            )
            return {r[column]: r["cnt"] for r in rows}
        return dict(self.df[column].value_counts().head(topk).to_dict())

    def anti_join(
        self, column: str, other: "DFAdapter", other_column: str, allow_null: bool = False
    ) -> int:
        """Perform an anti-join and return the count of rows not found in *other*."""
        source_df = self.df
        if allow_null:
            if self.engine == "spark":
                source_df = source_df.filter(source_df[column].isNotNull())
            else:
                source_df = source_df[source_df[column].notna()]

        if self.engine == "spark" and other.engine == "spark":
            return int(
                source_df.join(
                    other.df, source_df[column] == other.df[other_column], how="left_anti"
                ).count()
            )
        # Fallback for Pandas or mixed engines
        ref_values = other.distinct_values(other_column, limit=None)
        if self.engine == "spark":
            return int(source_df.filter(~self._spark().col(column).isin(ref_values)).count())
        return len(source_df[~source_df[column].isin(ref_values)])

    def sample(self, max_rows: int = 10000) -> Any:
        """Return a sample of the data as a Pandas DataFrame."""
        if self.engine == "spark":
            total = self.count()
            if total <= max_rows:
                return self.df.toPandas()
            fraction = max_rows / total
            return self.df.sample(withReplacement=False, fraction=fraction, seed=42).toPandas()

        if len(self.df) <= max_rows:
            return self.df
        return self.df.sample(n=max_rows, random_state=42)

    def filter_where(self, sql_condition: str) -> int:
        if self.engine == "spark":
            name = f"_quality_{uuid.uuid4().hex[:8]}"
            self.df.createOrReplaceTempView(name)
            try:
                return int(
                    self.df.sparkSession.sql(
                        f"SELECT COUNT(*) FROM {name} WHERE {sql_condition}"
                    ).collect()[0][0]
                )
            finally:
                self.df.sparkSession.catalog.dropTempView(name)
        try:
            return len(self.df.query(sql_condition))
        except Exception as e:
            raise QualityEngineError(f"Pandas query failed: {e}", engine_type=self.engine) from e

    def to_pandas(self) -> Any:
        return self.df if self.engine == "pandas" else self.df.toPandas()


class CheckSeverity(StrEnum):
    ERROR = "ERROR"
    WARNING = "WARNING"

    @classmethod
    def from_str(cls, value: str) -> "CheckSeverity":
        if isinstance(value, cls):
            return value
        try:
            return cls[value.upper()]
        except KeyError as exc:
            raise ValueError(
                f"Invalid severity: {value!r}. Must be one of {[e.value for e in cls]}"
            ) from exc

    def is_error(self) -> bool:
        return self == CheckSeverity.ERROR

    def is_warning(self) -> bool:
        return self == CheckSeverity.WARNING


@dataclass
class CheckResult:
    check_name: str
    passed: bool
    severity: CheckSeverity = CheckSeverity.ERROR
    message: str = ""
    details: Dict[str, Any] = field(default_factory=dict)
    executed_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def __post_init__(self) -> None:
        if isinstance(self.severity, str):
            self.severity = CheckSeverity.from_str(self.severity)

    @property
    def is_error(self) -> bool:
        return not self.passed and self.severity == CheckSeverity.ERROR

    @property
    def is_warning(self) -> bool:
        return not self.passed and self.severity == CheckSeverity.WARNING

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_name": self.check_name,
            "passed": self.passed,
            "severity": self.severity.value,
            "message": self.message,
            "details": self.details,
            "executed_at": self.executed_at,
        }


@dataclass
class QualityReport:
    dataset_name: str
    passed: bool
    results: List[CheckResult] = field(default_factory=list)
    run_id: Optional[str] = None
    workspace_path: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    elapsed_seconds: float = 0.0
    score: float = 1.0
    # Persistence failures (report/baseline/history): not a check failure (the
    # result still holds) but an operational problem (a full disk) the caller sees.
    persistence_warnings: List[str] = field(default_factory=list)
    # True once a quality gate actually evaluated this report (not merely declared): the
    # gate, not the individual ERRORs, then decides whether the node fails.
    gate_decided: bool = field(default=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        normalized = []
        for r in self.results:
            if isinstance(r, CheckResult):
                normalized.append(r)
            elif isinstance(r, dict):
                try:
                    normalized.append(
                        CheckResult(
                            **{
                                k: v
                                for k, v in r.items()
                                if k
                                in {
                                    "check_name",
                                    "passed",
                                    "severity",
                                    "message",
                                    "details",
                                    "executed_at",
                                }
                            }
                        )
                    )
                except TypeError as e:
                    logger.warning(f"Failed to deserialize CheckResult: {e}")
                    continue
            else:
                raise TypeError(f"Invalid result type: {type(r)}")
        self.results = normalized

    @property
    def errors_count(self) -> int:
        return sum(1 for r in self.results if r.is_error)

    @property
    def warnings_count(self) -> int:
        return sum(1 for r in self.results if r.is_warning)

    @property
    def checks_count(self) -> int:
        return len(self.results)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset_name": self.dataset_name,
            "passed": self.passed,
            "score": self.score,
            "run_id": self.run_id,
            "workspace_path": self.workspace_path,
            "created_at": self.created_at,
            "elapsed_seconds": self.elapsed_seconds,
            "results": [r.to_dict() for r in self.results],
            "errors_count": self.errors_count,
            "warnings_count": self.warnings_count,
            "checks_count": self.checks_count,
            "persistence_warnings": self.persistence_warnings,
        }


class BaseQualityCheck(ABC):
    #: The config keys this check reads, so preflight can flag a misspelled
    #: parameter *before* the run instead of letting it fall through to the
    #: check's default. `QualityCheckEntrySchema` is `extra="allow"` on purpose
    #: — plugin checks registered through `register_check` define their own
    #: parameters and nothing here can know them — so without this a typo like
    #: `row_count: {minimum: 400}` would validate clean and run with no minimum.
    #:
    #: `None` means "undeclared": preflight validates the check's *name* but
    #: leaves its parameters alone. Every built-in check declares a set;
    #: third-party checks may, and get the same validation if they do.
    #: `COMMON_CHECK_PARAMS` is always accepted and need not be repeated, and
    #: keys starting with `_` are treated as engine-injected, never user config.
    CONFIG_PARAMS: ClassVar[Optional[FrozenSet[str]]] = None
    #: Optional ``{param: JSON-Schema fragment}`` (see ``ducta.check.params``): types
    #: and ranges for the parameters, enforced by ``ducta config validate`` and
    #: published to editors. Built-in checks are described there instead.
    CONFIG_SCHEMA: ClassVar[Optional[Dict[str, Dict[str, Any]]]] = None

    def __init__(self, name: str, severity: CheckSeverity = CheckSeverity.ERROR) -> None:
        self.name = name
        self.severity = severity

    def run(
        self, df: Any, config: Any, adapter: Any, context_datasets: Optional[Dict[str, Any]] = None
    ) -> CheckResult:
        """Execute this check; an exception becomes a failed result, not a raise.

        A config with ``enabled: false`` passes without running (the engine skips
        such entries; this covers a check called directly). Subclasses implement
        only :meth:`_run_impl`.
        """
        if not getattr(config, "enabled", True):
            return self._create_result(True, "Check disabled")
        try:
            return self._run_impl(df, config, adapter, context_datasets)
        except Exception as e:  # noqa: BLE001 — logged: quality reporting is best-effort
            logger.exception(f"Error executing '{self.name}' check: {e}")
            return self._create_result(
                False, f"Check execution failed: {str(e)}", {"error": str(e)}
            )

    @abstractmethod
    def _run_impl(
        self, df: Any, config: Any, adapter: Any, context_datasets: Optional[Dict[str, Any]] = None
    ) -> CheckResult: ...

    def _create_result(
        self,
        passed: bool,
        message: str,
        details: Optional[Dict[str, Any]] = None,
        severity: Optional[CheckSeverity] = None,
    ) -> CheckResult:
        return CheckResult(
            check_name=self.name,
            passed=passed,
            severity=severity or self.severity,
            message=message,
            details=details or {},
        )

    def _missing_columns_result(self, columns: List[str], adapter: Any) -> Optional[CheckResult]:
        """Fail when a configured column does not exist in the dataset.

        A column the user named and that is not there is a failed check, not a
        skipped one: `null_rate` on `columns: [idd]` must not report "all columns
        within threshold" having checked nothing.
        """
        available = set(adapter.get_columns())
        missing = [c for c in columns if c not in available]
        if not missing:
            return None
        return self._create_result(
            False,
            f"Column(s) not found in dataset: {', '.join(missing)}",
            {"missing_columns": missing, "available_columns": sorted(available)},
        )

    def _column_errors_result(
        self, column_errors: Dict[str, str], details: Dict[str, Any]
    ) -> Optional[CheckResult]:
        """Fail when a column that exists could not be evaluated (see above)."""
        if not column_errors:
            return None
        details["_column_errors"] = column_errors
        return self._create_result(
            False,
            f"Could not evaluate column(s) {', '.join(column_errors)} — inconclusive, "
            "not a pass",
            details,
        )

    def _get_context_adapter(
        self, dataset_name: str, context_datasets: Optional[Dict[str, Any]]
    ) -> Optional[Any]:
        if not context_datasets or dataset_name not in context_datasets:
            return None
        return DFAdapter(context_datasets[dataset_name])
