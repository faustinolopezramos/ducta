# Ducta Stream

> **The real-time streaming engine of Ducta.** Built on Spark **Structured Streaming**, it turns declarative node configuration into managed streaming queries — reading from Kafka/Kinesis/Delta/files, applying registered transforms, writing to multiple sinks, and supervising the whole pipeline's health and lifecycle.

## At a glance

| | |
|---|---|
| **Purpose** | Run and supervise Spark Structured Streaming pipelines end to end |
| **Layer** | Streaming execution engine |
| **Depends on** | `setting` (`Context`, `FormatPolicy`, dependency inference); lazily `check` (micro-batch quality), `gate` (MERGE, predicates), `mlrun` (model scoring), `core` (`MLNodeContext`) |
| **Used by** | `core` (`StreamingExecutor` / `HybridExecutor`), `console` (`ducta stream plan`, node state) |
| **Key entry points** | `StreamingPipelineManager`, `StreamingQueryManager`, `StreamingReaderFactory` / `StreamingWriterFactory` |
| **Install** | `pip install "ducta[spark]"` |

## Where it fits

```mermaid
flowchart TD
    console["console · CLI"] --> core
    setting["setting · Config foundation"] --> core["core · Orchestration"]
    core --> gate["gate · Data I/O"]
    core --> stream["stream · Streaming"]
    core --> check["check · Data quality"]
    core --> mlrun["mlrun · MLOps"]
    style stream fill:#4f46e5,stroke:#312e81,color:#fff
```

---

## 1. Overview

### For Non-Technical Users
Some data never stops arriving — clicks, transactions, sensor readings. Ducta Stream keeps pipelines **running continuously** and reacting to new data the moment it lands:
*   **Connects to live sources** (message queues, event streams, changing tables) and processes records as they arrive.
*   **Watches itself** — each streaming step is health-monitored, and a stalled or failed query is detected and reported instead of silently hanging.
*   **Recovers safely** — progress is checkpointed, so a restart resumes where it left off rather than reprocessing everything.

### For Technical Users
Ducta Stream is the Structured Streaming layer, implementing:
*   **Pluggable readers/writers**: factories for Kafka, Kinesis, Delta, file, `rate` and `socket` sources, and for Kafka, Delta, Parquet, JSON, CSV, console and memory sinks (`readers.py`, `writers.py`).
*   **Query lifecycle management**: `StreamingQueryManager` creates and starts queries, resolves and sanitizes checkpoint paths (traversal-safe), releases a checkpoint when its query ends, and hosts the `TransformationRegistry` for user-registered transforms (`query_manager.py`).
*   **Pipeline supervision**: `StreamingPipelineManager` starts nodes in dependency **waves** (independent queries launch in parallel), enforces max-concurrency, retries transient Delta warm-up errors, and drives graceful shutdown (`pipeline_manager.py`). A query that **fails while running** is restarted from its checkpoint by the completion watcher (`restart_node`) after a doubling backoff (`streaming_restart_backoff_seconds`, default 10, capped at 300 s), at most `streaming_restart_max_attempts` times (default 3; 0 = off); the node reads `restarting` meanwhile, then `failed` with `gave up after N restart(s): …` in `failed_nodes`. A stop cancels a scheduled restart; a query that ends cleanly is not restarted; ten stable minutes reset the count.
*   **Health monitoring** (`health.py`): per-query `QueryHealthMonitor` detects stalls (no progress *report* — a new batch or a new `lastProgress.timestamp` — past a timeout of at least 5 minutes and three trigger intervals, so an idle source is not a stalled one) and surfaces query exceptions, with a short-TTL status cache to avoid excess py4j RPC.
*   **Push-model metrics**: `DuctaProgressListener` + `StreamingProgressSink` capture batch durations/throughput from Spark's `StreamingQueryListener`, feeding the adaptive trigger without polling (`progress_listener.py`). For stateful queries they also keep the watermark, rows/bytes in state, rows dropped as late, the source lag (Kafka `maxOffsetsBehindLatest`, Delta `numFilesOutstanding`) and the sources Spark reads — in the status (`NodeState`), the journal and the certificate's per-node summary.
*   **Planning and status display**: `plan.py` resolves a pipeline without Spark (per node: what it reads and writes, trigger, effective checkpoint, and the problems that would stop it) for `ducta stream plan`, the CLI's start summary and the per-node `node_summaries` in the status; `node_state.py` reads one node out of a status snapshot (`active`/`failed`/`skipped`/`stopped`, plus `idle` or `stalled` health) so the CLI table and the API agree. Summaries name places, never connection options.
*   **Validation**: format compatibility, checkpoint requirements, output mode and `continuous` trigger against the sink (Spark's own rules, checked before start), and DAG topological sort with cycle detection (`validators.py`). `ducta stream plan` also reports a `file_stream` without `schema` (error: Spark cannot infer it for a stream) and warns about a stateful node without `shuffle_partitions` (fixed in its checkpoint on the first run) and an `append` merge without `merge.dedupe_order_by`.
*   **Failures a restart cannot fix** (`health.is_retryable` / `hint_for`): a state that no longer matches the node's logic (`StateSchemaNotCompatible`), a merge batch with a repeated key, a configuration or analysis error, an `on_malformed: fail` message. The node fails at once — `failed (not restarted: the same error would repeat): …` plus what to do — instead of being restarted from the same checkpoint into the same error.
*   **Reset** (`reset.py`, `ducta stream reset`): removes the checkpoint of each stream node and the `_spark_metadata` log of a parquet/json/csv sink (kept, Spark would skip the reprocessed batches as already written; a node that now writes per micro-batch refuses to start while one is left, since Spark readers would never list its new files — `micro_batch.leftover_sink_log`), refusing while the journal shows a live run and any folder that is not a checkpoint; data, quarantine and journal are kept, cloud paths are listed.
*   **Kafka messages** (`readers.py`): with `parse_json` + `json_schema` the value becomes columns next to `key`, `timestamp`, `topic`, `partition`, `offset` (`headers` with `includeHeaders`); a message field of the same name wins and that Kafka column is left out. `on_malformed`: `quarantine` (default; Spark's corrupt-record column becomes `_ducta_malformed` and the micro-batch sink diverts those rows), `fail` (`FAILFAST`), `keep` (NULL fields). A kafka sink without `value` gets `to_json(struct(*))` (`writers.kafka_payload`).
*   **Micro-batch path**: `micro_batch.py`. A node with `output.mode: merge`, `quarantine` or `quality` is written through `foreachBatch`: `reject_when` rows go to quarantine, then the node's checks run (a blocking gate quarantines the whole batch), then the rest is appended or merged. It reuses `ducta.gate.writers.DeltaMerge` and `ducta.check.ValidationPhaseRunner`. Delta writes are idempotent per batch (`txnAppId` is the query id read from the checkpoint, `txnVersion` the batch id). Each batch is cached for its reads; one Spark cannot cache (after a `max(struct)` / `max_by` aggregation, `key not found: <column>`) is processed, checks included, uncached (`MicroBatchSink._cache`, `check.measure.NO_CACHE_ATTR`), with one warning per node.
*   **Journal and events**: `journal.py` writes each run to `<output_path>/<env>/.ducta/streams/<pipeline>/<run_id>/` (`run.json`, `batches.jsonl`). `StreamingPipelineManager.add_listener` reports `finished` (each node's outcome), plus the live `stream_failed`, `stream_stalled`, `stream_quarantine` and `stream_recovered`, checked by a health daemon every `streaming_health_interval_seconds`. `StreamingExecutor` records the outcome in the run's ledger (so its certificate), and ducta-server can send them as `alerts:` (Ducta itself sends none).

---

## 2. Configuration & Schemas

A streaming pipeline is a pipeline file whose nodes are `kind: stream` (`type:
streaming` is deduced; a mix with batch nodes is `hybrid`). A stream node's
`stream.input` / `stream.output` is either **inline** (below) or a **catalog
dataset's name**: the loader (`setting/project/compiler.py`) turns a name into
the same inline spec — format, path, options, partitioning, merge — plus
`dataset: <name>`, so this module needs nothing else, and the validator
connects the stream to the nodes that read or write that dataset. Either way
the loader compiles each node into the document this module reads (`input`,
`output`, `streaming`, `function`, `dependencies`). A `file_stream` reads
`input.path` (or the older `input.options.path`). A named sink takes its options and
partitioning from the catalog (`write.options`, `write.partition`), never from
`defaults.stream.output`; e.g. `output: silver.orders.enriched`:

*   **`stream.input.format`**: `kafka` | `kinesis` | `delta_stream` (alias `delta`) | `file_stream` (with `file_format`) | `socket` | `rate`, with format-specific `options`. A `delta_stream` streams appended data; `options.readChangeFeed: true` streams the change feed, and only then does `auto_enable_cdf` (default true) enable CDF on a table without it. The reader never alters a table it merely reads.
*   **`stream.output.format`**: `kafka` | `delta` | `parquet` | `json` | `csv` | `console` | `memory`, with `path` and `options`.
*   **Connectors**: a local session gets the Kafka and Delta jars built for the installed PySpark when a node uses `kafka` / `delta` (`setting.contexts.Context._get_spark_ml_config`); `spark_config`'s `spark.jars.packages` is merged with them.
*   **`stream.streaming`**: `checkpoint_location`, `trigger` (`processing_time`, `once`, `available_now`, `continuous`, `adaptive`), `output_mode` (`append`/`update`/`complete`), `watermark`, `shuffle_partitions`.
*   **`run`** (on the node) + **`stream.params`**: `module:function`, compiled to `function: {key: "module:function", params}`; the key is imported and registered on first use (`query_manager.register_entry_point`, also used by `stream.plan`). **`stream.transform`**: `{key, module, params}` — a transform from the registry; `module` is imported so its `register_transforms(registry)` runs first. Not both. A transform with an `ml_context` parameter receives the node's model.
*   **`stream.model`**: a registered model (`{name, stage | version}` or `{source: mlflow, uri}`), resolved by `ducta.mlrun.serving` when the query starts and pinned for its lifetime. Without a transform the built-in scorer applies it; `StreamingPipelineManager` reports it per node under `served_models`.
*   **`after`**: intra-pipeline ordering; independent nodes in the same wave start concurrently. When an upstream has a terminating trigger (`once`/`available_now`), its dependants start after it finishes — and are skipped if it ended with an error.
*   **`stream.output.mode` / `merge`**: `merge` upserts each batch into a Delta sink by `merge.keys` (the catalog's merge block; `dedupe_order_by` keeps the latest row per key, applied by `ducta.gate.writers.DeltaMerge`, the first batch's create included). **`stream.quarantine`**: `{reject_when: <SQL predicate>, path}`. The node's **`quality:`** is checked on every batch. See "Micro-batch path" above.
*   **Settings** (`settings:` in `ducta.yaml`): `max_streaming_pipelines`, `checkpoints_base`, `streaming_transform_modules`, `streaming_node_start_retries`, `streaming_node_start_retry_delay_seconds`, `streaming_node_start_parallelism`, `streaming_status_cache_ttl_seconds`, `streaming_shuffle_partitions`, `streaming_adaptive_base_interval`, `streaming_adaptive_max_interval_seconds`, `streaming_disable_backpressure_defaults`, `streaming_quality_report_every`, `streaming_health_interval_seconds` (0 = off), `streaming_restart_max_attempts`, `streaming_restart_backoff_seconds`, `streaming_quarantine_alert_interval_seconds`, `stream_journal_dir`.

Checkpoint base resolution order: node `streaming.checkpoint_location` → `checkpoints_base` → `context.output_path/streaming_checkpoints` (a system temp fallback is deliberately **not** allowed). The latter two are resolved by `CheckpointManager.determine_checkpoint_base`, which applies the Ducta storage convention (see `ducta.core.README`): scoped by `${output_path}/${environment}`, and still env-scoped even when `checkpoints_base` doesn't reference the environment itself — otherwise every environment's checkpoints would collide in one directory. A node's own `streaming.checkpoint_location` is used as given (not env-scoped for you — build it from `${paths.output}/${env}` as below). Whichever base wins, it is only a **base**: the checkpoint of a node is `<base>/<pipeline>/<node>`, so the example below checkpoints at `…/_ckpt/events/enrich_events`.

Node state (`node_state.py`): `active` (plus `idle`/`stalled` health), `restarting`, `failed`, `skipped`, `stopped`. Pipeline `status`: `running`, `partial_failure` (a node failed to start, was skipped, is restarting, or is stalled), `failed` (no node started), `completed` (every query ended cleanly), `stopped`, `error`. The status changes in one place (`_set_status_locked` in `pipeline_manager.py`): `failed`/`error` are never undone, and once a run has ended its status can only get worse, so a stop after a node failed for good ends `partial_failure`, not `stopped`. The trigger `adaptive` derives its start interval from the batch durations earlier runs of the same node measured (`StreamingProgressSink`, keyed by `pipeline::node`, seeded from the previous run's journal), falling back to `streaming_adaptive_base_interval`.

**Joins** are written in the transform. A stream-static join names its static side in `stream.lookups: {param: catalog dataset}`: the loader puts each in the transform's `params[param]` as `{dataset, format, path, options}` (and, in a hybrid pipeline, makes the node wait for the batch node writing it), and `lookups.read_lookup` reads it on each call. A stream-stream join reads the other side through `df.sparkSession` with a watermark on both sides; the node declares one `input`, and its `sources` in the status show what Spark really reads. See "Joins" in `docs/streaming.rst`.

---

## 3. Configuration Examples

```yaml
# pipelines/events.yaml — a Kafka → Delta stream node
type: streaming
requires_dates: false
nodes:
  enrich_events:
    kind: stream
    run: pipelines.transforms:enrich
    stream:
      input:
        format: kafka
        options:
          kafka.bootstrap.servers: localhost:9092
          subscribe: events
          startingOffsets: latest
      output:
        format: delta
        path: ${paths.output}/${env}/silver/events
      streaming:
        checkpoint_location: ${paths.output}/${env}/_ckpt
        trigger: {type: processing_time, interval: 10 seconds}
        output_mode: append
```

```yaml
# ducta.yaml
version: 2
project: events
paths: {input: data, output: data}
settings:
  max_streaming_pipelines: 5
  streaming_node_start_parallelism: 8
```

---

## 4. Python Quickstart

### Step 1: Register transforms and start a pipeline
```python
import ducta
from ducta.stream import StreamingPipelineManager

context = ducta.load_project("path/to/project", env="dev")
manager = StreamingPipelineManager(context, max_concurrent_pipelines=5)

# Register a transform used by node functions
registry = manager.query_manager.transformation_registry
registry.register("enrich", lambda df: df.withColumn("ingested", df["ts"]))

execution_id = manager.start_pipeline("events", context.pipelines_config["events"])
```

### Step 2: Monitor health
```python
status = manager.get_pipeline_status(execution_id)
print(status["status"], status["active_queries"], status.get("health_monitors"))
```

### Step 3: Control the lifecycle
```python
# Restart a single node (stop + re-start its query)
manager.restart_node(execution_id, "enrich_events")

# Wait for terminating triggers (once / available_now) to finish
manager.wait_for_pipeline_done(execution_id, timeout=300)

# Graceful stop
manager.stop_pipeline(execution_id, graceful=True)
```

### Step 4: Clear checkpoints (offline maintenance)
```python
# Refuses to run while the pipeline has active executions; traversal-safe.
# Covers the project default and every node's own checkpoint_location; only a
# directory holding checkpoint data (offsets/commits/metadata) is deleted, and
# checkpoints on cloud storage are listed under result["manual"].
result = manager.clear_pipeline_checkpoints("events")
print(result["status"], result["cleared"], result.get("manual"))
```

### Step 5: Shut everything down
```python
manager.shutdown(timeout_seconds=30)   # stops queries, detaches listener, releases the pool
```
