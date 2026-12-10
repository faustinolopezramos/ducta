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

# The numbers the distribution checks share: decile cuts, shares per cut, PSI.
#
# A numeric column is summarised by the cuts between its deciles (``quantiles``) and
# the share of its values in each bin between them (``bin_shares``); a later frame is
# binned on the same cuts, and the population stability index compares the two
# share lists. Bins follow ``numpy.histogram`` with open outer ends: bin *j* holds
# ``cut[j-1] <= x < cut[j]``, the first everything below the first cut, the last
# everything from the last cut up.

from typing import Any, Dict, List, Mapping, Optional, Sequence

from ducta.check.core import DFAdapter

#: Deciles: ten bins, the usual resolution for PSI.
PSI_BINS = 10
#: A share of 0 would make the log infinite; it is clipped to this.
PSI_EPSILON = 1e-4
#: The PSI a constant reference gets against a frame that is not that constant.
PSI_MAX = 10.0
#: Rank error of Spark's approximate deciles for the baseline.
_QUANTILE_ERROR = 0.01
#: Rule-of-thumb PSI bands: < 0.1 stable, 0.1–0.2 moderate, > 0.2 a real shift.
PSI_SHIFT = 0.2


def inner_cuts(values: Any) -> List[float]:
    """The distinct cuts between the deciles of *values* (finite numbers only)."""
    import numpy as np

    edges = np.unique(np.quantile(values, np.linspace(0, 1, PSI_BINS + 1)))
    return [float(e) for e in edges[1:-1]] if len(edges) > 2 else []


def shares_on(values: Any, cuts: Sequence[float]) -> List[float]:
    """Share of *values* in each bin the *cuts* make (``len(cuts) + 1`` bins)."""
    import numpy as np

    if len(values) == 0:
        return [0.0] * (len(cuts) + 1)
    edges = np.concatenate([[-np.inf], np.asarray(cuts, dtype=float), [np.inf]])
    counts = np.histogram(values, edges)[0]
    return [float(c) / len(values) for c in counts]


def psi(reference: Sequence[float], current: Sequence[float]) -> float:
    """Population stability index between two share lists over the same bins."""
    import numpy as np

    ref = np.clip(np.asarray(reference, dtype=float), PSI_EPSILON, None)
    cur = np.clip(np.asarray(current, dtype=float), PSI_EPSILON, None)
    return float(np.sum((cur - ref) * np.log(cur / ref)))


def column_shares(adapter: DFAdapter, column: str, cuts: Sequence[float]) -> Optional[List[float]]:
    """Share of the non-missing values of *column* in each bin, ``None`` when it has none.

    One aggregation on Spark (no rows leave the cluster); the column in memory on
    pandas. NaN counts as missing, as everywhere else in the checks.
    """
    return columns_shares(adapter, {column: cuts})[column]


def columns_shares(
    adapter: DFAdapter, cuts_by_column: Mapping[str, Sequence[float]]
) -> Dict[str, Optional[List[float]]]:
    """:func:`column_shares` of several columns, in one Spark job."""
    if adapter.engine == "spark":
        from pyspark.sql import functions as F  # type: ignore

        exprs = []
        layout = []
        for column, cuts in cuts_by_column.items():
            values = adapter._without_nan(column)
            bounds = [None, *cuts, None]
            for j in range(len(bounds) - 1):
                condition = values.isNotNull()
                if bounds[j] is not None:
                    condition = condition & (values >= F.lit(bounds[j]))
                if bounds[j + 1] is not None:
                    condition = condition & (values < F.lit(bounds[j + 1]))
                exprs.append(F.sum(F.when(condition, 1).otherwise(0)))
            layout.append((column, len(bounds) - 1))
        if not exprs:
            return {}
        row = list(adapter.df.select(*exprs).collect()[0])
        shares: Dict[str, Optional[List[float]]] = {}
        position = 0
        for column, bins in layout:
            counts = [int(v or 0) for v in row[position : position + bins]]
            position += bins
            total = sum(counts)
            shares[column] = [c / total for c in counts] if total else None
        return shares
    import numpy as np
    import pandas as pd

    result: Dict[str, Optional[List[float]]] = {}
    for column, cuts in cuts_by_column.items():
        present = pd.to_numeric(adapter.df[column], errors="coerce").to_numpy(dtype=float)
        present = present[np.isfinite(present)]
        result[column] = shares_on(present, cuts) if len(present) else None
    return result


def numeric_summary(adapter: DFAdapter, columns: List[str]) -> Dict[str, Dict[str, Any]]:
    """``{column: {mean, std, quantiles, bin_shares}}`` for the numeric *columns*.

    What the baseline keeps of a number column. On Spark: one job for the moments, one
    ``approxQuantile`` for every column's cuts and one job per column for its shares;
    no rows are collected to the driver.
    """
    summary: Dict[str, Dict[str, Any]] = {}
    if not columns:
        return summary
    if adapter.engine == "spark":
        adapter.prefetch(moment_columns=columns)
        probabilities = [i / PSI_BINS for i in range(PSI_BINS + 1)]
        cleaned = adapter.df.select(*[adapter._without_nan(c).alias(c) for c in columns])
        # 1 % rank error: plenty for deciles, and far cheaper than an exact pass.
        all_edges = cleaned.approxQuantile(columns, probabilities, _QUANTILE_ERROR)
        cuts_by_column: Dict[str, List[float]] = {}
        for column, edges in zip(columns, all_edges, strict=False):
            mean, std = adapter.mean_std(column)
            if mean is None:
                continue
            distinct = sorted(set(float(e) for e in edges))
            cuts_by_column[column] = distinct[1:-1] if len(distinct) > 2 else []
            summary[column] = {
                "mean": float(mean),
                "std": _float(std),
                "quantiles": cuts_by_column[column],
            }
        for column, shares in columns_shares(adapter, cuts_by_column).items():
            if shares is not None:
                summary[column]["bin_shares"] = shares
        return summary
    import numpy as np
    import pandas as pd

    for column in columns:
        values = pd.to_numeric(adapter.df[column], errors="coerce").to_numpy(dtype=float)
        values = values[np.isfinite(values)]
        if len(values) == 0:
            continue
        cuts = inner_cuts(values)
        summary[column] = {
            "mean": float(values.mean()),
            "std": float(values.std(ddof=1)) if len(values) > 1 else float("nan"),
            "quantiles": cuts,
            "bin_shares": shares_on(values, cuts),
        }
    return summary


def _float(value: Any) -> float:
    return float(value) if value is not None else float("nan")
