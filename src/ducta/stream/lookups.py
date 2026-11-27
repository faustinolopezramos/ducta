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

The static side of a stream-static join, named in the catalog.

A stream node's ``lookups: {customers: silver.dimensions.customers}`` reaches its
transform as ``params["customers"] = {dataset, format, path, options}`` (the loader
resolves the dataset; the path's placeholders are already expanded). ``read_lookup``
turns that into a DataFrame. Call it inside the transform, so each micro-batch reads
the table as it is then: a corrected dimension is picked up without a restart.
"""

from __future__ import annotations

from typing import Any, Mapping


def read_lookup(spark: Any, spec: Mapping[str, Any]) -> Any:
    """The DataFrame a ``lookups`` entry names (``spec`` is ``params[<name>]``)."""
    if not isinstance(spec, Mapping) or not (spec.get("path") or spec.get("table")):
        raise ValueError(
            "read_lookup takes a lookup from the transform's params "
            "(stream: {lookups: {name: <catalog dataset>}}), got "
            f"{spec!r}"
        )
    if spec.get("table") and not spec.get("path"):
        return spark.table(str(spec["table"]))
    reader = spark.read.format(str(spec.get("format") or "parquet"))
    options = spec.get("options") or {}
    if options:
        reader = reader.options(**{str(k): str(v) for k, v in options.items()})
    return reader.load(str(spec["path"]))
