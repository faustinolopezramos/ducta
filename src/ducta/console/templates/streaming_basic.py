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

The ``streaming_basic`` template: a file stream, cleaned and landed.
"""

from datetime import datetime
from typing import Dict, List, Optional

from ducta.console.templates.base import BaseTemplate


class StreamingBasicTemplate(BaseTemplate):
    """A working Structured Streaming project: file source -> transform -> sink.

    Streaming is the type whose configuration is least guessable from the batch
    scaffold, and until now it had no scaffold at all. Three things work
    differently here and each is wrong in a way that is hard to diagnose from a
    blank file:

    * a streaming node's ``run: module:function`` is called ``fn(df)`` or
      ``fn(df, params)`` — not with ``start_date``/``end_date``;
    * the tables the nodes hand to each other are catalog datasets, so the
      order between them is deduced, as in batch (no ``after``);
    * each node checkpoints in its own folder under one default base, so no
      node needs a ``checkpoint_location``.

    The source is ``file_stream`` on purpose: it runs with nothing installed but
    Spark, so the scaffold works before anyone stands up Kafka. The
    ``kafka``-shaped alternative is written out in the generated README.
    """

    TEMPLATE_NAME = "Streaming Basic"
    TEMPLATE_DESCRIPTION = (
        "Structured Streaming: file source, a transform per node, per-node checkpoints"
    )
    TEMPLATE_TYPE = "streaming_basic"
    ARCHITECTURE = "streaming"
    SAMPLE_MODULE = "pipelines.transforms"
    SAMPLE_MODULE_PATH = ("pipelines", "transforms.py")
    DEFAULT_PIPELINE = "events_stream"

    def project_yaml(self) -> str:
        return self._render(
            """\
# yaml-language-server: $schema=.ducta/schema/project.json
#
# The project: its name, where data lives, engine settings, and what changes
# per environment. The tables the stream nodes write are in catalog.yaml; the
# pipeline is in pipelines/events_stream.yaml.
version: 2
project: @@PROJECT@@
description: Structured Streaming - file source, a transform per node, per-node checkpoints

# Base directories. Reference them anywhere as ${paths.input} / ${paths.output}.
paths: {input: data, output: data}

settings:
  mode: local                  # local | distributed | databricks
  max_parallel_nodes: 4
  fail_on_error: true
  # off | record | required | signed: what a run can prove about itself.
  evidence_level: @@EVIDENCE@@
@@SPARK@@  # Upper bound on streaming pipelines running at once.
  max_streaming_pipelines: 5

# Every stream node runs like this unless it says otherwise. `trigger` is an
# interval ('5s', '2 minutes') or 'available_now' for a run that finishes.
defaults:
  stream:
    streaming: {trigger: 5s, output_mode: append}

# An environment states only what differs from the base project above.
environments:
  dev:
    settings: {log_level: DEBUG}
"""
            + self._sandbox_note()
            + """
# Free-form notes. Ducta does not read this block.
metadata:
  template: streaming_basic
  layers: [bronze, silver]
"""
        )

    def catalog_yaml(self) -> str:
        return """\
# yaml-language-server: $schema=.ducta/schema/catalog.json
#
# The tables the stream nodes write, by name. clean_events reads what
# ingest_events writes, so Ducta starts them in that order with no `after`
# (`ducta config graph` shows it). The watched source folder stays inline in
# the pipeline: no other node reads it. A stream appends: no write mode.
bronze.events.raw:
  description: The raw events, exactly as they arrived
  format: parquet
  path: ${paths.output}/${env}/bronze/events
  # A stream reading this table cannot infer its columns: say them.
  schema: event_id STRING, category STRING, amount DOUBLE, ts TIMESTAMP
  metadata: {owner: data-team}      # who answers for this table

silver.events.clean:
  description: Complete events with an ingest time
  format: parquet
  path: ${paths.output}/${env}/silver/events
  metadata: {owner: data-team}
"""

    def pipeline_yamls(self) -> Dict[str, str]:
        return {
            "events_stream": """\
# yaml-language-server: $schema=../.ducta/schema/pipeline.json
#
# A stream node differs from a batch node in three ways:
#   * its `run: module:function` takes (df) or (df, params), with `stream.params`
#     as params: no start_date/end_date, a stream has no date range;
#   * it reads and writes catalog tables by name, and the order between nodes is
#     deduced from them (no `after:`);
#   * each node checkpoints in <output>/<env>/streaming_checkpoints/<pipeline>/<node>
#     (`ducta stream plan` shows where). To replay a source from the start:
#     `ducta stream reset -p events_stream`.
description: Ingest a file stream, clean it, and land it as Delta-ready Parquet
type: streaming
requires_dates: false        # a stream has no date range: it runs until stopped
metadata: {owner: data-team}  # who answers for this pipeline

nodes:
  ingest_events:
    description: "Bronze: land the raw event stream exactly as it arrives"
    kind: stream
    stream:
      input:
        format: file_stream
        # `file_format`, not options.format: Spark has no "format" option, so it
        # would be accepted and ignored.
        file_format: json
        # Top level, not inside options, and required: a stream cannot infer its
        # schema. Get it wrong and you get an empty stream, not an error.
        schema: event_id STRING, category STRING, amount DOUBLE, ts TIMESTAMP
        options:
          path: ${paths.input}/events
          # One file per micro-batch, so the demo shows several batches instead
          # of swallowing every seed file at once.
          maxFilesPerTrigger: 1
      output: bronze.events.raw

  clean_events:
    description: "Silver: drop incomplete events and stamp an ingest time"
    kind: stream
    run: pipelines.transforms:clean_events
    stream:
      params: {min_amount: 0.0}
      input: bronze.events.raw       # what ingest_events writes: it starts first
      output: silver.events.clean
"""
        }

    def get_sample_data(self) -> Optional[str]:
        """No CSV seed: the generator writes JSON events into the watched folder."""
        return None

    #: Seed events dropped into ``data/events/`` so the stream has something to
    #: read on the first run. Two carry a null amount, so `clean_events` has
    #: real work to do and the row counts visibly differ between layers.
    SAMPLE_EVENTS = [
        '{"event_id": "e1", "category": "electronics", "amount": 42.5, "ts": "2026-01-01T10:00:00"}',
        '{"event_id": "e2", "category": "grocery", "amount": 7.25, "ts": "2026-01-01T10:00:05"}',
        '{"event_id": "e3", "category": "apparel", "amount": null, "ts": "2026-01-01T10:00:09"}',
        '{"event_id": "e4", "category": "home", "amount": 88.0, "ts": "2026-01-01T10:00:14"}',
        '{"event_id": "e5", "category": "toys", "amount": null, "ts": "2026-01-01T10:00:21"}',
    ]

    def generate_sample_code(self) -> Optional[str]:
        return '''"""
Streaming transforms for the `events_stream` pipeline.

A streaming transform is NOT a batch node function. It takes the streaming
DataFrame and returns one; it gets no ``start_date``/``end_date``, because a
stream has no date range. Two shapes are accepted:

    def fn(df)            -> DataFrame
    def fn(df, params)    -> DataFrame     # `params` is the node's stream.params

The node names it in pipelines/events_stream.yaml:

    run: pipelines.transforms:clean_events
    stream: {params: {min_amount: 0.0}, ...}

Run `ducta stream run -e dev -p events_stream` and drop another .json file into
data/events/ to watch it picked up.
"""
from typing import Any, Dict

from loguru import logger


def clean_events(df: Any, params: Dict[str, Any] | None = None) -> Any:
    """Drop events with no amount, and stamp when Ducta saw them.

    This is where a streaming job earns its silver layer: the bronze node lands
    everything, and this one decides what counts as usable. The two seed events
    with a null amount are dropped here, so bronze and silver visibly differ.
    """
    from pyspark.sql import functions as F

    params = params or {}
    min_amount = float(params.get("min_amount", 0.0))

    cleaned = (
        df.filter(F.col("amount").isNotNull())
        .filter(F.col("amount") >= F.lit(min_amount))
        .withColumn("ingested_at", F.current_timestamp())
    )
    logger.info("clean_events: filtering nulls and amounts below {}", min_amount)
    return cleaned
'''

    def quick_start(self) -> List[str]:
        pipeline = self.DEFAULT_PIPELINE
        return [
            "# Check it, and see what each node reads, writes and checkpoints (no Spark)",
            "ducta check -e dev",
            f"ducta stream plan -e dev -p {pipeline}",
            "",
            "# Start the stream (runs until you stop it)",
            f"ducta stream run -e dev -p {pipeline}",
            "",
            "# Ctrl+C in that terminal stops it. To watch it live in the web app:",
            "pip install ducta-server && ducta-server ui",
        ]

    def readme(self) -> str:
        """README for a streaming project, which runs differently from a batch one."""
        return f"""# {self.project_name}

A **Structured Streaming** pipeline built with **Ducta**.

## Run it

```bash
pip install -r requirements.txt

# Start the stream (runs until you stop it)
ducta stream run -e dev -p events_stream
```

The stream lives in that terminal: **Ctrl+C stops it** (the queries finish their
current batch) and prints a closing summary; SIGTERM (`docker stop`, systemd) stops it
the same way. From another terminal, `ducta stream status -e dev -p events_stream`
reads the run's journal: its status and the batches and rows each node read. To
watch a stream live, start it from the web app
(`pip install ducta-server && ducta-server ui`, then **Start stream** on the pipeline).

`data/events/` ships five seed events. Two have a null `amount`, so the silver
layer visibly drops rows the bronze layer kept. Drop another `.json` file into
that folder while the stream runs and watch it get picked up.

## What is different from a batch pipeline

**1. A stream node's function takes the micro-batch, not dates.**

```yaml
clean_events:
  kind: stream
  run: pipelines.transforms:clean_events
  stream:
    params: {{min_amount: 0.0}}
```

It is called `fn(df)` or `fn(df, params)` — no `start_date`/`end_date`, because a
stream has no date range. (`stream.transform: {{key: ...}}` still names a
transform registered by a module's `register_transforms(registry)`.)

**2. The order is deduced.** `clean_events` reads `bronze.events.raw`, the
catalog table `ingest_events` writes, so it starts after it; no `after:` needed.
`ducta config graph` shows what waits for what.

**3. Checkpoints need no setting.** Each node checkpoints in its own folder under
`<output>/<env>/streaming_checkpoints`; `ducta stream plan` shows where. Set
`streaming.checkpoint_location` only to move that base.
To replay a source from the beginning, run `ducta stream reset -p events_stream`
(`--node <node>` for one node): it removes the checkpoint and the sink's
`_spark_metadata` log. Deleting only the checkpoint is not enough: Spark would take
the replayed batches for ones already written and skip them.

## A run that finishes: backfills and CI

With a terminating trigger the queries process what exists and stop; a node
waits for the node it reads from to finish first. Set it for one environment
in `ducta.yaml`:

```yaml
environments:
  sandbox:
    pipelines.events_stream.nodes.ingest_events.stream.streaming.trigger: {{type: available_now}}
    pipelines.events_stream.nodes.clean_events.stream.streaming.trigger: {{type: available_now}}
```

```bash
ducta stream run --pipeline events_stream --env sandbox --mode sync
```

## Switching the source to Kafka

Replace the `input` block of `ingest_events`:

```yaml
input:
  format: kafka
  options:
    kafka.bootstrap.servers: "localhost:9092"
    subscribe: "events"
    startingOffsets: "latest"
```

Kafka delivers `key`/`value` as bytes, so your transform casts them:
`df.selectExpr("CAST(value AS STRING) as json")` and then `from_json`.

## Layout

```
{self.project_name}/
├── ducta.yaml                    # project, paths, settings, per-environment overrides
├── catalog.yaml                  # the tables the stream nodes write
├── pipelines/events_stream.yaml  # the pipeline and its stream nodes
├── pipelines/transforms.py       # your streaming transforms
└── data/events/                  # the watched source directory
```

Generated on: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
"""
