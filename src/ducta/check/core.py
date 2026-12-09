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
    def __init__(self, results: list, dataset_name: str, run_id: Optional[str] = None) -> None:
        self.results = results
        self.dataset_name = dataset_name
        self.run_id = run_id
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
    def __init__(self, gate_result: Any, dataset_name: str, run_id: Optional[str] = None) -> None:
        self.gate_result = gate_result
        self.dataset_name = dataset_name
        self.run_id = run_id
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
    def __init__(self, df: Any) -> None:
        self.df = df
        self.engine = self._detect_engine()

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
        return self.df.count() if self.engine == "spark" else len(self.df)

    def get_columns(self) -> List[str]:
        return self.df.columns if self.engine == "spark" else list(self.df.columns)

    def get_schema(self) -> Dict[str, str]:
        """Return {column_name: type_as_string}, comparable across pandas/Spark."""
        if self.engine == "spark":
            return {field.name: str(field.dataType) for field in self.df.schema.fields}
        return {col: str(dtype) for col, dtype in self.df.dtypes.items()}

    def null_count(self, column: str) -> int:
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
        if self.engine == "spark":
            F = self._spark()
            exprs = []
            for i, column in enumerate(columns):
                missing = F.isnull(F.col(column))
                if self._is_spark_floating(column):
                    missing = missing | F.isnan(F.col(column))
                exprs.append(F.sum(F.when(missing, 1).otherwise(0)).alias(f"_n{i}"))
            row = self.df.select(*exprs).collect()[0]
            return {column: int(row[i] or 0) for i, column in enumerate(columns)}
        counts = self.df[columns].isna().sum()
        return {column: int(counts[column]) for column in columns}

    def _is_spark_floating(self, column: str) -> bool:
        return dict(self.df.dtypes).get(column) in ("double", "float")

    def min_max(self, column: str) -> Tuple[Optional[float], Optional[float]]:
        if self.engine == "spark":
            F = self._spark()
            values = F.col(column)
            if self._is_spark_floating(column):
                # Spark orders NaN above every number, so one NaN made max() NaN, and
                # `NaN > max` is False: a 1e9 next to a NaN passed `range`. NaN is left
                # out, as pandas leaves it out (null_count counts it as missing).
                values = F.when(~F.isnan(values), values)
            r = self.df.select(F.min(values), F.max(values)).collect()[0]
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
        if self.engine == "spark":
            F = self._spark()
            values = F.col(column)
            if self._is_spark_floating(column):
                values = F.when(~F.isnan(values), values)
            r = self.df.select(F.avg(values), F.stddev(values)).collect()[0]
            return r[0], r[1]
        return _none_if_nan(self.df[column].mean()), _none_if_nan(self.df[column].std())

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
    # Persistence failures (report/baseline/history) used to only log a
    # warning — invisible to whatever's reading the execution response. Not a
    # check failure (the data quality result itself is still valid), but a
    # real operational problem (e.g. a full disk) that was easy to miss.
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
    #: parameters and nothing here can know them — which is exactly why a typo
    #: like `row_count: {minimum: 400}` used to validate clean and then run the
    #: check with no minimum at all.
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
        """Execute this check, converting any exception into a failed result
        instead of propagating it. Every concrete check previously repeated
        this exact try/except around its own logic — factored here once so
        subclasses implement only :meth:`_run_impl`."""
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

        Per-column checks used to catch the lookup error for a misspelled or
        dropped column, log it, and move on — so `null_rate` on `columns: [idd]`
        reported "all columns within threshold" having checked nothing. A column
        the user named explicitly and that is not there is a failed check, not
        a skipped one.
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
