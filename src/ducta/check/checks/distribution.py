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

Distribution quality checks.
"""

from functools import lru_cache
from typing import Any, ClassVar, Dict, FrozenSet, List, Optional, Tuple

from loguru import logger  # type: ignore

from ducta.check.core import (
    BaseQualityCheck,
    CheckResult,
    CheckSeverity,
    DFAdapter,
    QualityEngineError,
    register_check,
)
from ducta.check.stats import PSI_SHIFT, column_shares, psi


@lru_cache(maxsize=1)
def _scipy_available() -> bool:
    """Whether scipy can be imported. Checked once up front (not per-column)
    so a missing dependency surfaces as a clear failure instead of being
    swallowed by each column's individual try/except and silently producing
    a false PASS ("no drift"/"all tests passed") once every column errors.
    """
    try:
        import scipy  # noqa: F401

        return True
    except ImportError:
        return False


def _compared_as_categories(reference: Any, adapter: DFAdapter, column: str) -> bool:
    """Whether *column* is compared by category shares (else by deciles).

    As the baseline stored it, so like is compared with like; by the column's type
    when the baseline does not have it.
    """
    if isinstance(reference, dict):
        if "value_counts" in reference:
            return True
        if "quantiles" in reference or "mean" in reference:
            return False
    return not adapter.is_numeric(column)


def _baseline_keys(counts: Dict[Any, int]) -> Dict[str, int]:
    """Category counts keyed the way the stored baseline keys them.

    The baseline is built from ``value_counts`` of the non-null values with every key
    passed through ``str`` (JSON has no dates). The live counts carry the raw keys
    (``Timestamp``, ``date``, ``None``), which shared no key with the baseline, so a
    stable date or nullable column scored a Jensen-Shannon of ~0.83 and read as drift.
    """
    keyed: Dict[str, int] = {}
    for key, count in counts.items():
        if key is None or (isinstance(key, float) and key != key):
            continue
        keyed[str(key)] = keyed.get(str(key), 0) + int(count)
    return keyed


@register_check("drift_detection")
class DriftDetectionCheck(BaseQualityCheck):
    """Detects distribution drift comparing current vs baseline using Jensen-Shannon divergence."""

    CONFIG_PARAMS: ClassVar[FrozenSet[str]] = frozenset(
        {
            "columns",
            "jensen_shannon_threshold",
            "psi_threshold",
            "min_categories",
            "topk_categories",
            "use_scipy",
        }
    )

    def __init__(self) -> None:
        super().__init__("drift_detection", CheckSeverity.WARNING)

    def _run_impl(
        self,
        df: Any,
        config: Any,
        adapter: DFAdapter,
        context_datasets: Optional[Dict[str, Any]] = None,
    ) -> CheckResult:
        """Compare each column's distribution with the baseline's.

        A number column is binned on the baseline's decile cuts and compared with the
        population stability index; any other column compares its category shares
        (Jensen-Shannon, or chi-square without SciPy). A status flipping from 90 % to
        10 % ``paid`` and an amount tripling are both drift.
        """

        columns = getattr(config, "columns", [])
        if not columns:
            return self._create_result(True, "No columns configured for drift detection", {})

        missing = self._missing_columns_result(columns, adapter)
        if missing is not None:
            return missing

        threshold = float(getattr(config, "jensen_shannon_threshold", 0.1))
        psi_threshold = float(getattr(config, "psi_threshold", PSI_SHIFT))
        use_scipy = getattr(config, "use_scipy", True)
        min_categories = int(getattr(config, "min_categories", 2))
        # How many categories to fetch per column for the comparison: independent of
        # min_categories, which is a minimum, not a cap.
        topk_categories = int(getattr(config, "topk_categories", 100))
        fetch_topk = max(topk_categories, min_categories)

        baseline = getattr(config, "_baseline", None)
        if not baseline:
            return self._create_result(
                True, "No baseline yet: the first run that passes saves it", {}
            )

        categorical = [c for c in columns if _compared_as_categories(baseline.get(c), adapter, c)]
        if categorical and use_scipy and not _scipy_available():
            return self._create_result(
                False,
                "SciPy is required for drift detection (use_scipy=True) but is not "
                "installed. Run `pip install scipy`, or set use_scipy=false to use "
                "the chi-square distance instead.",
                {},
                severity=CheckSeverity.WARNING,
            )

        details: Dict[str, Any] = {}
        column_errors: Dict[str, str] = {}
        for column in columns:
            try:
                reference = baseline.get(column) or {}
                if column in categorical:
                    details[column] = self._categorical(
                        adapter, column, reference, fetch_topk, min_categories, use_scipy, threshold
                    )
                else:
                    details[column] = self._numeric(adapter, column, reference, psi_threshold)
            except Exception as e:  # noqa: BLE001 — logged: a check's failure becomes its result
                logger.exception(f"Error detecting drift in column '{column}': {e}")
                column_errors[column] = str(e)
        return self._outcome(columns, details, column_errors)

    def _outcome(
        self, columns: List[str], details: Dict[str, Any], column_errors: Dict[str, str]
    ) -> CheckResult:
        """The check's result from each column's verdict."""
        compared = [c for c in columns if c in details and "skipped" not in details[c]]
        drifts = [f"Column '{c}': {details[c]['why']}" for c in compared if details[c]["drifted"]]
        details["_columns_evaluated"] = len(compared)
        details["_columns_configured"] = len(columns)
        if drifts:
            if column_errors:
                details["_column_errors"] = column_errors
            return self._create_result(
                False,
                f"Distribution drift detected in {len(drifts)} column(s): {'; '.join(drifts)}",
                details,
            )
        errored = self._column_errors_result(column_errors, details)
        if errored is not None:
            return errored
        if not compared:
            # passed=False at WARNING: a clean pass with nothing compared must not
            # read as one. The details say why each column was not compared.
            reasons = "; ".join(
                f"'{c}': {details[c]['skipped']}"
                for c in columns
                if "skipped" in details.get(c, {})
            )
            return self._create_result(
                False,
                f"No column could be compared (0/{len(columns)}) — inconclusive, not a "
                f"pass: {reasons}",
                details,
                severity=CheckSeverity.WARNING,
            )
        return self._create_result(True, "No distribution drift detected", details)

    @staticmethod
    def _numeric(
        adapter: DFAdapter, column: str, reference: Dict[str, Any], psi_threshold: float
    ) -> Dict[str, Any]:
        """PSI of today's values over the baseline's decile cuts."""
        cuts = reference.get("quantiles")
        expected = reference.get("bin_shares")
        if not isinstance(cuts, list) or not isinstance(expected, list):
            return {
                "skipped": "the baseline has no deciles for this number column (it was "
                "saved by an earlier version); the next run that passes renews it"
            }
        current = column_shares(adapter, column, cuts)
        if current is None:
            return {"skipped": "no values today"}
        value = psi(expected, current)
        return {
            "method": "psi",
            "psi": value,
            "threshold": psi_threshold,
            "drifted": value > psi_threshold,
            "why": f"PSI {value:.3f} > {psi_threshold}",
        }

    def _categorical(
        self,
        adapter: DFAdapter,
        column: str,
        reference: Dict[str, Any],
        fetch_topk: int,
        min_categories: int,
        use_scipy: bool,
        threshold: float,
    ) -> Dict[str, Any]:
        """Distance between today's category shares and the baseline's."""
        baseline_counts = reference.get("value_counts") or {}
        if not baseline_counts:
            return {"skipped": "the baseline has no categories for this column"}
        current_counts = _baseline_keys(adapter.value_counts(column, topk=fetch_topk))
        if len(current_counts) < min_categories:
            return {
                "skipped": f"{len(current_counts)} categor"
                f"{'y' if len(current_counts) == 1 else 'ies'} today, "
                f"min_categories is {min_categories}"
            }
        distance = self._compute_distribution_distance(current_counts, baseline_counts, use_scipy)
        return {
            "method": "jensen_shannon" if use_scipy else "chi_square",
            "drift_distance": float(distance),
            "threshold": float(threshold),
            "current_categories": len(current_counts),
            "baseline_categories": len(baseline_counts),
            "drifted": distance > threshold,
            "why": f"drift {distance:.3f} > {threshold}",
        }

    @staticmethod
    def _compute_distribution_distance(
        current: Dict[Any, int],
        baseline: Dict[Any, int],
        use_scipy: bool,
    ) -> float:
        """Compute distribution distance (Jensen-Shannon or chi-square)."""
        if use_scipy:
            try:
                from scipy.spatial.distance import jensenshannon  # type: ignore

                if not current or not baseline:
                    return 0.0

                # Align on union of all categories to guarantee positional match
                all_categories = sorted(
                    set(current.keys()) | set(baseline.keys()),
                    key=str,
                )

                current_vals = [current.get(k, 0) for k in all_categories]
                baseline_vals = [baseline.get(k, 0) for k in all_categories]

                current_sum = sum(current_vals) or 1
                baseline_sum = sum(baseline_vals) or 1

                current_dist = [v / current_sum for v in current_vals]
                baseline_dist = [v / baseline_sum for v in baseline_vals]

                return float(jensenshannon(current_dist, baseline_dist))
            except ImportError as exc:
                raise QualityEngineError(
                    "SciPy is required for DriftDetectionCheck with Jensen-Shannon divergence. "
                    "Run `pip install scipy`.",
                    engine_type="",
                ) from exc
        else:
            return DriftDetectionCheck._compute_chi_square_distance(current, baseline)

    @staticmethod
    def _compute_chi_square_distance(current: Dict[Any, int], baseline: Dict[Any, int]) -> float:
        """Chi-square distance between the two *distributions*.

        Both sides are turned into shares first: dividing only by the baseline total made
        a 1M-row batch against a baseline sampled from 100k rows "drift" hugely even when
        the distributions were identical.
        """
        current_total = sum(current.values()) or 1
        baseline_total = sum(baseline.values()) or 1
        distance = 0.0
        for key in set(current) | set(baseline):
            p_current = current.get(key, 0) / current_total
            p_baseline = baseline.get(key, 0) / baseline_total
            if p_baseline == 0:
                distance += p_current
            else:
                distance += ((p_current - p_baseline) ** 2) / p_baseline
        return distance


@register_check("statistical")
class StatisticalCheck(BaseQualityCheck):
    """Executes statistical hypothesis tests (normality, distribution, correlation)."""

    CONFIG_PARAMS: ClassVar[FrozenSet[str]] = frozenset(
        {"alpha", "columns", "max_rows", "min_samples", "test_type"}
    )
    TESTS: ClassVar[Tuple[str, ...]] = ("shapiro", "ks", "chi_square")

    def __init__(self) -> None:
        super().__init__("statistical", CheckSeverity.WARNING)

    def _run_impl(
        self,
        df: Any,
        config: Any,
        adapter: DFAdapter,
        context_datasets: Optional[Dict[str, Any]] = None,
    ) -> CheckResult:
        """Execute statistical check."""

        test_type = getattr(config, "test_type", "shapiro")
        columns = getattr(config, "columns", [])
        alpha = getattr(config, "alpha", 0.05)
        min_samples = getattr(config, "min_samples", 30)

        if test_type not in self.TESTS:
            # No branch ran for an unknown test, yet the column still counted as
            # evaluated: `test_type: shapiro_wilk` reported "All statistical tests passed".
            return self._create_result(
                False,
                f"Unknown test_type {test_type!r}: no test was run. "
                f"Use one of {', '.join(self.TESTS)}.",
                {"test_type": test_type},
                severity=CheckSeverity.ERROR,
            )

        if not columns:
            return self._create_result(True, "No columns configured for statistical test", {})

        missing = self._missing_columns_result(columns, adapter)
        if missing is not None:
            return missing

        if not _scipy_available():
            return self._create_result(
                False,
                f"SciPy is required for statistical tests ('{test_type}') but is not "
                "installed. Run `pip install scipy`.",
                {},
                severity=CheckSeverity.WARNING,
            )

        # Sample data for driver-side statistical tests to avoid OOM
        max_rows = getattr(config, "max_rows", 100000)
        pdf = adapter.sample(max_rows=max_rows)
        details, column_errors, columns_evaluated = self._test_columns(
            pdf, columns, test_type, alpha, min_samples
        )
        details["_columns_evaluated"] = columns_evaluated
        details["_columns_configured"] = len(columns)

        # Check if any test failed
        failed_tests = [
            k for k, v in details.items() if isinstance(v, dict) and not v.get("passed", True)
        ]

        if failed_tests:
            if column_errors:
                details["_column_errors"] = column_errors
            return self._create_result(
                False,
                f"Statistical tests failed for {len(failed_tests)} column(s)",
                details,
            )

        errored = self._column_errors_result(column_errors, details)
        if errored is not None:
            return errored

        if columns_evaluated == 0:
            # See AnomalyDetectionCheck in temporal.py for why this is
            # `passed=False` rather than a clean pass.
            return self._create_result(
                False,
                f"No columns could be evaluated (0/{len(columns)} had enough samples) "
                "— inconclusive, not a pass",
                details,
                severity=CheckSeverity.WARNING,
            )

        return self._create_result(True, f"All statistical tests passed (α={alpha})", details)

    def _test_columns(
        self, pdf: Any, columns: List[str], test_type: str, alpha: float, min_samples: int
    ) -> Tuple[Dict[str, Any], Dict[str, str], int]:
        """``(details, column_errors, evaluated)``: *test_type* run on each column of the sample."""
        details: Dict[str, Any] = {}
        column_errors: Dict[str, str] = {}
        columns_evaluated = 0

        for column in columns:
            try:
                if column not in pdf.columns:
                    # Present in the dataset (checked above) but absent from
                    # the driver-side sample: an adapter problem, not a pass.
                    column_errors[column] = "column missing from sampled data"
                    continue

                data = pdf[column].dropna().values
                if len(data) < min_samples:
                    continue

                getattr(self, f"_test_{test_type}")(data, alpha, column, details)
                columns_evaluated += 1

            except Exception as e:  # noqa: BLE001 — logged: a check's failure becomes its result
                logger.warning(
                    f"Error in statistical test '{test_type}' for column '{column}': {e}"
                )
                column_errors[column] = str(e)
        return details, column_errors, columns_evaluated

    @staticmethod
    def _test_shapiro(data: Any, alpha: float, column: str, details: Dict) -> None:
        """Execute Shapiro-Wilk normality test."""
        try:
            from scipy.stats import shapiro  # type: ignore

            if len(data) < 5000:
                stat, p_value = shapiro(data)
            else:
                # Sample for large datasets; fixed seed for reproducibility
                import numpy as np  # type: ignore

                rng = np.random.default_rng(seed=42)
                sample = rng.choice(data, 5000, replace=False)
                stat, p_value = shapiro(sample)

            details[f"{column}_shapiro"] = {
                "statistic": float(stat),
                "p_value": float(p_value),
                "alpha": float(alpha),
                "passed": p_value > alpha,
            }
        except ImportError as exc:
            raise QualityEngineError(
                "SciPy is required for StatisticalCheck (Shapiro test). Run `pip install scipy`.",
                engine_type="",
            ) from exc

    @staticmethod
    def _test_ks(data: Any, alpha: float, column: str, details: Dict) -> None:
        """Execute Kolmogorov-Smirnov test."""
        try:
            from scipy.stats import kstest  # type: ignore

            stat, p_value = kstest(data, "norm", args=(data.mean(), data.std()))

            details[f"{column}_ks"] = {
                "statistic": float(stat),
                "p_value": float(p_value),
                "alpha": float(alpha),
                "passed": p_value > alpha,
            }
        except ImportError as exc:
            raise QualityEngineError(
                "SciPy is required for StatisticalCheck (KS test). Run `pip install scipy`.",
                engine_type="",
            ) from exc

    @staticmethod
    def _test_chi_square(data: Any, alpha: float, column: str, details: Dict) -> None:
        """Execute Chi-square test."""
        try:
            import numpy as np  # type: ignore
            from scipy.stats import chisquare  # type: ignore

            # Create categorical test
            binned = np.histogram(data, bins=10)[0]
            expected = np.ones_like(binned) * (len(data) / len(binned))

            stat, p_value = chisquare(binned, expected)

            details[f"{column}_chi_square"] = {
                "statistic": float(stat),
                "p_value": float(p_value),
                "alpha": float(alpha),
                "passed": p_value > alpha,
            }
        except ImportError as exc:
            raise QualityEngineError(
                "SciPy is required for StatisticalCheck (Chi-square test). "
                "Run `pip install scipy`.",
                engine_type="",
            ) from exc
