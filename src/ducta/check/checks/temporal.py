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

Temporal quality checks.
"""

import math
from datetime import date, datetime, timezone
from typing import Any, ClassVar, Dict, FrozenSet, List, Optional, cast

from loguru import logger

from ducta.check.core import (
    BaseQualityCheck,
    CheckResult,
    CheckSeverity,
    DFAdapter,
    register_check,
)


def _finite(value: Any) -> bool:
    """Whether *value* is a real number (not None, NaN or infinite)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


#: Runs of the series a run is compared with, by default.
DEFAULT_WINDOW = 30
#: Passing runs needed before the series is trusted; until then the baseline is used.
DEFAULT_MIN_HISTORY = 5
#: While the series is short: the largest change of the mean against the baseline.
DEFAULT_MAX_RELATIVE_CHANGE = 0.3
#: The series' spread is never taken below this share of its level: a perfectly
#: stable mean would otherwise turn a 0.1 % wobble into an infinite z-score.
_MIN_RELATIVE_SPREAD = 0.01
ANOMALY_METRICS = ("mean", "null_rate")


def passing_runs(history: Any, window: Optional[int] = None) -> List[Dict[str, Any]]:
    """The history entries of runs that passed, oldest first, the last *window* of them.

    Only passing runs set what is normal: blocked or failed loads are often the very
    ones the temporal checks exist to catch.
    """
    runs = [
        h
        for h in history or []
        if isinstance(h, dict) and h.get("gate_action") != "block" and not h.get("errors_count")
    ]
    return runs[-window:] if window else runs


def anomaly_series_runs(history: Any, entry_name: str, window: int) -> List[Dict[str, Any]]:
    """The runs whose metrics make the series ``anomaly_detection`` compares with.

    The runs with no ERROR failure (``failed_checks`` lists only those; warnings do
    not count), and those that failed *only* on this check: a level that
    changes for good (a new market, a price rise) fails the first runs after it, and
    if those never entered the series the new level could never become normal — every
    run after it would fail, for good. Kept in, they take over the median once the
    change has lasted half the window, while a one-off spike does not move it.
    Runs blocked or failed for any other reason stay out. An entry written before
    ``failed_checks`` was recorded counts only if it passed.
    """
    runs = []
    for h in history or []:
        if not isinstance(h, dict):
            continue
        failed = h.get("failed_checks")
        if isinstance(failed, list) and h.get("gate_action") is not None:
            ok = set(failed) <= {entry_name}
        else:
            ok = h.get("gate_action") != "block" and not h.get("errors_count")
        if ok:
            runs.append(h)
    return runs[-window:] if window else runs


@register_check("anomaly_detection")
class AnomalyDetectionCheck(BaseQualityCheck):
    """Whether today's mean (or null rate) of a column leaves what past runs did.

    Compared with the same metric over the last ``window`` runs that passed: the
    z-score is today's distance from that series' mean in units of its standard
    deviation, so it measures how unusual *this load* is, not how far one row is from
    another (divided by the rows' spread, a mean 62 % up stays under 3). Until
    ``min_history`` passing runs
    exist, the mean is compared with the baseline's by relative change
    (``max_relative_change``) instead.
    """

    CONFIG_PARAMS: ClassVar[FrozenSet[str]] = frozenset(
        {
            "columns",
            "z_score_threshold",
            "metrics",
            "window",
            "min_history",
            "max_relative_change",
        }
    )

    def __init__(self) -> None:
        super().__init__("anomaly_detection", CheckSeverity.ERROR)

    def _run_impl(
        self,
        df: Any,
        config: Any,
        adapter: DFAdapter,
        context_datasets: Optional[Dict[str, Any]] = None,
    ) -> CheckResult:
        """Execute anomaly detection check."""

        columns = list(getattr(config, "columns", None) or [])
        if not columns:
            return self._create_result(True, "No columns configured for anomaly detection", {})

        missing = self._missing_columns_result(columns, adapter)
        if missing is not None:
            return missing

        metrics = getattr(config, "metrics", None) or ["mean"]
        if isinstance(metrics, str):
            metrics = [metrics]
        unknown = [m for m in metrics if m not in ANOMALY_METRICS]
        if unknown:
            return self._create_result(
                False,
                f"Unknown anomaly metric(s) {unknown}: use {', '.join(ANOMALY_METRICS)}",
                {},
            )
        limits = {
            "threshold": float(getattr(config, "z_score_threshold", 3.0)),
            "min_history": int(getattr(config, "min_history", DEFAULT_MIN_HISTORY)),
            "max_change": float(
                getattr(config, "max_relative_change", DEFAULT_MAX_RELATIVE_CHANGE)
            ),
        }
        window = int(getattr(config, "window", DEFAULT_WINDOW))
        baseline = getattr(config, "_baseline", None) or {}
        entry_name = getattr(config, "_entry_name", None) or self.name
        runs = anomaly_series_runs(getattr(config, "_history", None), entry_name, window)
        recorded = any(
            _finite(_metric_of(run, column, metric))
            for run in runs
            for column in columns
            for metric in metrics
        )
        if not baseline and not recorded:
            # Nothing to compare with yet (history entries written before the metrics
            # were recorded carry none): the first run, not an inconclusive one.
            return self._create_result(
                True, "No baseline yet: the first run that passes saves it", {}
            )

        details: Dict[str, Any] = {}
        column_errors: Dict[str, str] = {}
        for column in columns:
            try:
                today = self._today(adapter, column, metrics)
            except Exception as e:  # noqa: BLE001 — reported per column; the others still count
                logger.exception(f"Error measuring column '{column}' for anomalies: {e}")
                column_errors[column] = str(e)
                continue
            for metric in metrics:
                key = column if metric == "mean" else f"{column}.{metric}"
                details[key] = self._verdict_for(
                    today.get(metric), column, metric, runs, baseline, limits
                )
        return self._outcome(details, column_errors, len(columns), len(metrics))

    def _verdict_for(
        self,
        value: Optional[float],
        column: str,
        metric: str,
        runs: List[Dict[str, Any]],
        baseline: Dict[str, Any],
        limits: Dict[str, Any],
    ) -> Dict[str, Any]:
        """One metric of one column judged against its series (or the baseline)."""
        if value is None:
            return {"skipped": "no non-null values" if metric == "mean" else "no rows"}
        series = [float(v) for v in (_metric_of(run, column, metric) for run in runs) if _finite(v)]
        return self._judge(value, series, baseline.get(column, {}), metric, **limits)

    def _outcome(
        self, details: Dict[str, Any], column_errors: Dict[str, str], columns: int, metrics: int
    ) -> CheckResult:
        """The check's result from each metric's verdict."""
        verdicts = {k: v for k, v in details.items() if "skipped" not in v}
        anomalies = [f"'{k}' {v['why']}" for k, v in verdicts.items() if v["anomalous"]]
        details["_columns_evaluated"] = len(verdicts)
        details["_columns_configured"] = columns
        if anomalies:
            if column_errors:
                details["_column_errors"] = column_errors
            return self._create_result(
                False,
                f"Anomalies detected in {len(anomalies)} metric(s): {'; '.join(anomalies)}",
                details,
            )
        errored = self._column_errors_result(column_errors, details)
        if errored is not None:
            return errored
        if not verdicts:
            # passed=False at WARNING: a pass with nothing behind it must not read as one.
            return self._create_result(
                False,
                f"No metric could be evaluated (0 of {columns * metrics}): see "
                "the details — inconclusive, not a pass",
                details,
                severity=CheckSeverity.WARNING,
            )
        return self._create_result(True, "No anomalies detected", details)

    @staticmethod
    def _today(adapter: DFAdapter, column: str, metrics: List[str]) -> Dict[str, Optional[float]]:
        """Today's value of each metric of *column* (``None``: nothing to measure)."""
        today: Dict[str, Optional[float]] = {}
        if "mean" in metrics:
            mean, _std = adapter.mean_std(column)
            # float() first: Spark's mean of a decimal column is a Decimal.
            number = float(mean) if mean is not None else None
            today["mean"] = number if _finite(number) else None
        if "null_rate" in metrics:
            rows = adapter.count()
            today["null_rate"] = adapter.null_count(column) / rows if rows else None
        return today

    @staticmethod
    def _judge(
        value: float,
        series: List[float],
        reference: Dict[str, Any],
        metric: str,
        *,
        threshold: float,
        min_history: int,
        max_change: float,
    ) -> Dict[str, Any]:
        """The verdict on one metric of one column, as the report's details show it.

        Against the series: a robust z-score, today's distance from the series'
        median in units of its scaled median absolute deviation (1.4826 × MAD, the
        standard deviation for normal data), so one past spike moves neither. While
        the series is short, the mean is compared by relative change with the
        series' median, or with the baseline before any run is recorded.
        """
        import statistics

        if len(series) >= min_history:
            center = statistics.median(series)
            spread = 1.4826 * statistics.median(abs(v - center) for v in series)
            scale = max(spread, _MIN_RELATIVE_SPREAD * abs(center), 1e-9)
            z_score = abs(value - center) / scale
            return {
                "method": f"series of {len(series)} run(s)",
                "current": value,
                "series_median": center,
                "series_spread": spread,
                "z_score": z_score,
                "threshold": threshold,
                "anomalous": z_score > threshold,
                "why": f"{value:.6g} is {z_score:.2f} spreads from the recent median "
                f"{center:.6g} (threshold {threshold})",
            }
        if metric != "mean":
            return {"skipped": f"building history ({len(series)} of {min_history} runs)"}
        base: Any = statistics.median(series) if series else reference.get("mean")
        against = f"the median of {len(series)} run(s)" if series else "the baseline"
        if not _finite(base):
            return {
                "skipped": f"no baseline mean, building history ({len(series)} of "
                f"{min_history} runs)"
            }
        change = abs(value - base) / max(abs(base), 1e-9)
        return {
            "method": f"relative change while the history builds ({len(series)} of "
            f"{min_history} runs)",
            "current": value,
            "reference": base,
            "relative_change": change,
            "max_relative_change": max_change,
            "anomalous": change > max_change,
            "why": f"mean {value:.6g} is {change:.0%} away from {against} {base:.6g} "
            f"(max {max_change:.0%})",
        }


def _metric_of(run: Dict[str, Any], column: str, metric: str) -> Any:
    metrics = run.get("metrics")
    if not isinstance(metrics, dict):
        return None
    entry = metrics.get(column)
    return entry.get(metric) if isinstance(entry, dict) else None


@register_check("incremental_volume")
class IncrementalVolumeCheck(BaseQualityCheck):
    """Detects incomplete data loads by comparing to historical average row count."""

    CONFIG_PARAMS: ClassVar[FrozenSet[str]] = frozenset(
        {"min_historical_samples", "min_threshold_ratio", "window"}
    )

    def __init__(self) -> None:
        super().__init__("incremental_volume", CheckSeverity.WARNING)

    def _run_impl(
        self,
        df: Any,
        config: Any,
        adapter: DFAdapter,
        context_datasets: Optional[Dict[str, Any]] = None,
    ) -> CheckResult:
        """Execute incremental volume check."""

        current_count = adapter.count()
        min_threshold_ratio = getattr(config, "min_threshold_ratio", 0.5)
        min_historical_samples = getattr(config, "min_historical_samples", 5)

        # Only the loads that passed set the norm (as ThresholdAdvisor does): blocked
        # or failed runs — often the empty, broken loads this check exists to catch —
        # dragged the mean down. And only the recent ones: against the mean of every
        # run ever kept, a table that grew tenfold let a load 60 % below its current
        # size pass. The median of the last `window` passing runs is the norm.
        window = int(getattr(config, "window", DEFAULT_WINDOW))
        history = [
            h
            for h in passing_runs(getattr(config, "_history", None))
            if isinstance(h.get("row_count"), (int, float))
        ][-window:]
        if len(history) < min_historical_samples:
            return self._create_result(
                True,
                f"Insufficient history samples ({len(history)} passing run(s) < "
                f"{min_historical_samples})",
                {},
            )

        import statistics

        historical_mean = statistics.median(h["row_count"] for h in history)

        if historical_mean == 0:
            return self._create_result(True, "Historical median is zero", {})

        ratio = current_count / historical_mean

        details = {
            "current_count": current_count,
            "historical_median": float(historical_mean),
            "runs_compared": len(history),
            "ratio": float(ratio),
            "min_threshold_ratio": float(min_threshold_ratio),
        }

        if ratio < min_threshold_ratio:
            return self._create_result(
                False,
                f"Row count {current_count} is {ratio:.2%} of the median {historical_mean:.0f} "
                f"of the last {len(history)} passing run(s) (threshold {min_threshold_ratio:.0%})",
                details,
            )

        return self._create_result(
            True,
            f"Row count {current_count} is {ratio:.2%} of the median of the last "
            f"{len(history)} passing run(s) (threshold {min_threshold_ratio:.0%})",
            details,
        )


#: How far ahead of this machine's clock the latest timestamp may be (clock skew).
_FUTURE_TOLERANCE_HOURS = 1.0


@register_check("freshness")
class FreshnessCheck(BaseQualityCheck):
    """Validates data freshness (simple or business calendar mode)."""

    CONFIG_PARAMS: ClassVar[FrozenSet[str]] = frozenset(
        {
            "column",
            "holidays",
            "max_age_business_days",
            "max_age_hours",
            "weekends_included",
        }
    )

    def __init__(self) -> None:
        super().__init__("freshness", CheckSeverity.ERROR)

    def _run_impl(
        self,
        df: Any,
        config: Any,
        adapter: DFAdapter,
        context_datasets: Optional[Dict[str, Any]] = None,
    ) -> CheckResult:
        """Execute freshness check."""

        column = getattr(config, "column", None)
        if not column:
            return self._create_result(False, "Freshness check requires 'column' parameter", {})

        max_date = self._get_max_date_value(adapter, column)
        if max_date is None:
            return self._create_result(False, f"Column '{column}' has no dates", {})

        # A date in the future is not fresh data, it is wrong data (a unit or time-zone
        # bug, a placeholder like 9999-12-31): its negative age passed any threshold.
        latest_utc = max_date.replace(tzinfo=timezone.utc) if max_date.tzinfo is None else max_date
        ahead_hours = (latest_utc - datetime.now(timezone.utc)).total_seconds() / 3600
        if ahead_hours > _FUTURE_TOLERANCE_HOURS:
            return self._create_result(
                False,
                f"Latest value in '{column}' ({max_date.isoformat()}) is {ahead_hours:.1f}h "
                "in the future",
                {"max_date": max_date.isoformat(), "hours_in_future": float(ahead_hours)},
            )

        # Simple mode: max_age_hours
        if hasattr(config, "max_age_hours"):
            max_age_hours = config.max_age_hours
            now = datetime.now(timezone.utc)
            max_date_utc = (
                max_date.replace(tzinfo=timezone.utc) if max_date.tzinfo is None else max_date
            )
            age_hours = (now - max_date_utc).total_seconds() / 3600

            details = {
                "max_date": max_date.isoformat(),
                "age_hours": float(age_hours),
                "max_age_hours": float(max_age_hours),
            }

            if age_hours > max_age_hours:
                return self._create_result(
                    False,
                    f"Data age {age_hours:.1f}h exceeds threshold {max_age_hours}h",
                    details,
                )

            return self._create_result(
                True,
                f"Data is fresh: {age_hours:.1f}h old (max {max_age_hours}h)",
                details,
            )

        # Business calendar mode: max_age_business_days
        if hasattr(config, "max_age_business_days"):
            max_age_business_days = config.max_age_business_days
            holidays = getattr(config, "holidays", [])
            weekends_included = getattr(config, "weekends_included", False)

            now = datetime.now(timezone.utc)
            max_date_utc = (
                max_date.replace(tzinfo=timezone.utc) if max_date.tzinfo is None else max_date
            )

            business_days = self._count_business_days(
                max_date_utc.date(),
                now.date(),
                holidays,
                weekends_included,
            )

            details = {
                "max_date": max_date.isoformat(),
                "business_days_old": business_days,
                "max_age_business_days": max_age_business_days,
            }

            if business_days > max_age_business_days:
                return self._create_result(
                    False,
                    f"Data age {business_days} business days exceeds threshold {max_age_business_days}",
                    details,
                )

            return self._create_result(
                True,
                f"Data is fresh: {business_days} business days old",
                details,
            )

        return self._create_result(
            False,
            "Freshness check requires max_age_hours or max_age_business_days",
            {},
        )

    @staticmethod
    def _count_business_days(
        start_date: date,
        end_date: date,
        holidays: List[Any],
        include_weekends: bool,
    ) -> int:
        """Count business days between two dates (excluding weekends/holidays)."""
        from datetime import timedelta as td

        # Parse holidays
        holiday_dates = set()
        for h in holidays:
            # YAML and TOML load an unquoted `2024-12-25` as a date, not a string; a
            # skipped holiday would count as a business day after every long weekend.
            if isinstance(h, datetime):
                holiday_dates.add(h.date())
            elif isinstance(h, date):
                holiday_dates.add(h)
            else:
                try:
                    holiday_dates.add(datetime.fromisoformat(str(h)).date())
                except ValueError:
                    raise ValueError(
                        f"Invalid holiday {h!r}: use an ISO date such as 2024-12-25"
                    ) from None

        count = 0
        current = start_date
        while current < end_date:
            is_weekend = current.weekday() >= 5
            is_holiday = current in holiday_dates

            if not is_weekend or include_weekends:
                if not is_holiday:
                    count += 1

            current += td(days=1)

        return count

    @staticmethod
    def _get_max_date_value(adapter: DFAdapter, column: str) -> Optional[datetime]:
        """Get maximum date value from *column* without a full Pandas conversion.

        Uses the engine-native ``min_max`` aggregation (a single-pass query)
        instead of pulling the entire DataFrame to the driver just to compute
        ``max()``.  The result is normalised to a ``datetime`` object so the
        rest of the check is engine-agnostic.
        """
        try:
            _, max_val = adapter.min_max(column)
            if max_val is None:
                return None
            # Pandas Timestamp
            if hasattr(max_val, "to_pydatetime"):
                return cast(datetime, max_val.to_pydatetime())
            # Already a datetime
            if isinstance(max_val, datetime):
                if adapter.engine == "spark" and max_val.tzinfo is None:
                    # collect() gives a naive datetime in the driver's local time zone;
                    # calling it UTC shifted the age by the zone's offset.
                    return max_val.astimezone(timezone.utc)
                return max_val
            # Spark / Polars may return a date object — promote to datetime
            if isinstance(max_val, date):
                return datetime(max_val.year, max_val.month, max_val.day)
            # String fallback (ISO-8601)
            if isinstance(max_val, str):
                return datetime.fromisoformat(max_val)
            return max_val  # type: ignore[return-value]
        except Exception as e:  # noqa: BLE001 — logged: a check's failure becomes its result
            logger.warning(f"Failed to get max date from column '{column}': {e}")
            return None
