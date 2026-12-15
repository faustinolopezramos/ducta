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

Every pandas frame Ducta hands to Spark goes through :func:`to_spark`.

pandas 3 keeps text in its ``str`` type, whose missing value is ``NaN``. Spark's
row-by-row conversion (used when Arrow is off or falls back) writes that ``NaN`` as
the text ``"nan"``: a missing customer name became the name "nan", silently
(``tests/integration/test_type_contract.py``). Here every missing value in a text or
object column becomes ``None``, which Spark reads as null on every path and every
pandas version.
"""

from __future__ import annotations

from typing import Any


def spark_ready(frame: Any) -> Any:
    """*frame* with each missing value of its text and object columns as ``None``.

    The frame itself is never changed: a copy is made only when a column needs it.
    """
    from pandas.api.types import is_string_dtype

    fixed = None
    for position in range(frame.shape[1]):
        column = frame.iloc[:, position]
        if not is_string_dtype(column.dtype):
            continue
        missing = column.isna()
        if not missing.any():
            continue
        if fixed is None:
            fixed = frame.copy()
        fixed.isetitem(position, column.astype(object).where(~missing, None))
    return frame if fixed is None else fixed


def to_spark(spark: Any, frame: Any, schema: Any = None) -> Any:
    """``spark.createDataFrame`` for a pandas frame, with its missing text values null."""
    frame = spark_ready(frame)
    if schema is None:
        return spark.createDataFrame(frame)
    return spark.createDataFrame(frame, schema=schema)
