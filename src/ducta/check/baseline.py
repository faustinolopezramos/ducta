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

# The baseline: what a dataset looked like on a run that passed, kept so later runs
# can be compared with it, and how long it is kept.

from datetime import datetime, timezone
from typing import Any, Dict

from loguru import logger  # type: ignore

from ducta.check.core import DFAdapter, QualityConfigError
from ducta.check.stats import numeric_summary

#: Key of the baseline entry that describes the baseline itself, not a column.
BASELINE_META_KEY = "_meta"
#: Top categories kept per text column.
BASELINE_TOP_CATEGORIES = 100


def build_baseline(adapter: DFAdapter) -> Dict[str, Dict[str, Any]]:
    """What later runs are compared with: per column, and when it was taken.

    A number column keeps its mean, standard deviation, decile cuts and the share of
    rows between them (``drift_detection`` bins later frames on those cuts); any
    other column keeps its 100 most frequent values. ``_meta.created_at`` dates it,
    for ``settings.quality.baseline_max_age_days``. On Spark it is a handful of
    aggregations: no rows are collected to the driver.
    """
    columns = adapter.get_columns()
    numeric = [c for c in columns if adapter.is_numeric(c)]
    baseline: Dict[str, Dict[str, Any]] = {
        BASELINE_META_KEY: {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "rows": adapter.count(),
        }
    }
    try:
        baseline.update(numeric_summary(adapter, numeric))
    except Exception as e:  # noqa: BLE001 — a column that cannot be summarised is left out
        logger.warning(f"Failed to summarise the numeric columns for the baseline: {e}")
    for column in columns:
        if column in numeric:
            continue
        try:
            counts = adapter.value_counts(column, topk=BASELINE_TOP_CATEGORIES)
            # Keys as text, for JSON (and timestamps); missing values are not a category.
            baseline[column] = {
                "value_counts": {str(k): int(v) for k, v in counts.items() if not _is_missing(k)}
            }
        except Exception as e:  # noqa: BLE001 — logged: one column must not lose the baseline
            logger.warning(f"Failed to profile column '{column}': {e}")
    return baseline


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(value != value)  # NaN
    except Exception:  # noqa: BLE001 — an exotic key compares however it likes
        return False


#: Days a baseline is kept before a passing run replaces it.
DEFAULT_BASELINE_MAX_AGE_DAYS = 30


def baseline_max_age_days(context: Any) -> int:
    """``settings.quality.baseline_max_age_days`` of *context*, or the default."""
    settings = getattr(context, "global_config", None) if context is not None else None
    quality = settings.get("quality") if isinstance(settings, dict) else None
    value = quality.get("baseline_max_age_days") if isinstance(quality, dict) else None
    if value is None:
        return DEFAULT_BASELINE_MAX_AGE_DAYS
    try:
        days = int(value)
    except (TypeError, ValueError) as e:
        raise QualityConfigError(
            f"settings.quality.baseline_max_age_days must be a whole number of days "
            f"(0 = never renew), got {value!r}"
        ) from e
    if days < 0:
        raise QualityConfigError(
            f"settings.quality.baseline_max_age_days must be 0 or more, got {days}"
        )
    return days
