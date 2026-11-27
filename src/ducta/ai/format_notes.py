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

What the model is told about a pipeline that is not plain batch.

The system prompt (:data:`ducta.ai.builder.BASE_PROMPT`) describes batch
transform and ingest nodes. A fix or an extension of a streaming, hybrid or ML
pipeline also gets the notes of its type, in the request, so the system prompt
(and every prompt version measured with it) stays the same. Each YAML block
here is validated by the tests in a real project: the notes cannot drift from
the format.
"""

from __future__ import annotations

from typing import Any

import yaml  # type: ignore[import-untyped]

STREAM_NOTES = """\
# Stream nodes (this pipeline has them)
A stream node has `kind: stream` and no `run:`; its code is a registered transform.
`stream.input` and `stream.output` name catalog datasets (an inline source or sink is \
also accepted); a node reading another dataset of the project uses its name, never its path.
```yaml
  bronze.events_clean:
    kind: stream
    stream:
      input: raw.shop.events          # json/csv/parquet need `schema` in its catalog entry
      transform:
        key: clean_events             # the name the module registers
        module: pipelines.transforms
        params: {min_amount: 0.0}
      lookups: {customers: silver.crm.customers}   # a batch dataset the transform joins
      output: bronze.shop.events
      streaming:                      # how the query runs; never beside input/output
        output_mode: append           # append | update | complete
        trigger: {type: processing_time, interval: 10 seconds}
```
```python
from pyspark.sql import DataFrame, functions as F
from ducta.stream import read_lookup

def clean_events(df: DataFrame, params: dict) -> DataFrame:
    customers = read_lookup(df.sparkSession, params["customers"])
    return df.filter(F.col("amount") >= params.get("min_amount", 0)).join(customers, "customer_id")

def register_transforms(registry) -> None:
    registry.register("clean_events", clean_events)
```
- A transform takes `(df, params)` and returns a streaming DataFrame; the module must \
register it under `key`. Omit `transform` to copy the stream as it is.
- `checkpoint_location`, `trigger`, `output_mode`, `watermark` go under `streaming:`.
- parquet/json/csv sinks take `output_mode: append` only; running totals need \
`update` with a delta sink `mode: merge`.
- In a `hybrid` pipeline batch nodes run first: they cannot read a stream of the same pipeline.
"""

ML_NOTES = """\
# ML pipelines (this pipeline is one)
The split, hyperparameters and model version live in the pipeline file, not in code:
```yaml
split: {method: stratified, stratify_col: churned, test_size: 0.2, seed: 42}
hyperparams: {n_estimators: 200, max_depth: 8}
nodes:
  ml.train:
    run: pipelines.model:train
    ml_stage: training              # feature_engineering | training | evaluation | serving
    hyperparams: {max_depth: 6}     # merged over the pipeline's
    inputs: {features: ml.churn.features}
    outputs: [ml.churn.metrics]
```
```python
from ducta.mlrun import split_dataframe

def train(features, ml_context=None, **kwargs):
    df = features.toPandas()
    train_df, test_df = split_dataframe(df, ml_context.split, ml_context=ml_context)
    ...
```
- A node with `ml_stage: training` or `evaluation` under a pipeline `split:` MUST take \
`ml_context` and call `split_dataframe` with it, or it fails before writing.
- Never hard-code a split, a seed or hyperparameters in the function: read them from \
`ml_context` (`split`, `hyperparams`, `node_seed`).
"""


def pipeline_type(pipeline_text: str) -> str:
    """``batch``, ``ml``, ``streaming`` or ``hybrid``: declared, else deduced as the loader does."""
    try:
        doc: Any = yaml.safe_load(pipeline_text) or {}
    except yaml.YAMLError:
        return "batch"
    if not isinstance(doc, dict):
        return "batch"
    declared = doc.get("type")
    if declared in ("batch", "ml", "streaming", "hybrid"):
        return str(declared)
    nodes = doc.get("nodes")
    specs = [s for s in nodes.values() if isinstance(s, dict)] if isinstance(nodes, dict) else []
    streams = [s for s in specs if s.get("kind") == "stream"]
    if streams:
        return "streaming" if len(streams) == len(specs) else "hybrid"
    if any(s.get("ml_stage") or s.get("model") for s in specs):
        return "ml"
    return "batch"


def notes_for(pipeline_text: str) -> str:
    """The format notes a request about this pipeline file needs ("" for batch)."""
    kind = pipeline_type(pipeline_text)
    if kind in ("streaming", "hybrid"):
        return STREAM_NOTES
    if kind == "ml":
        return ML_NOTES
    return ""


__all__ = ["ML_NOTES", "STREAM_NOTES", "notes_for", "pipeline_type"]
