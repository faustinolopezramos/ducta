# Streaming pipelines (Spark Structured Streaming)

A pipeline with `type: streaming` (or `hybrid`, mixing batch and stream nodes) whose
nodes are `kind: stream`. `type` may be left out: it is deduced from the nodes. Start
from `ducta init project --type streaming` (a file stream that runs locally) or
`--type hybrid`.

`stream.input` / `stream.output` take either an inline source/sink (below) or a
**catalog dataset's name** — prefer the name whenever a batch node reads what the
stream writes, or the stream reads a dataset: only names connect nodes.

```yaml
land_events:
  kind: stream
  stream:
    input: raw.shop.events        # json/csv/parquet need `schema` in the catalog
    output: bronze.shop.events    # format delta|parquet|json|csv|kafka, write.mode append|merge
```

A named sink takes its options and partitioning from the catalog (`write.options`,
`write.partition`), not from `defaults.stream.output`. A batch pipeline reading the
stream's dataset does not wait for it; inside a `hybrid`
pipeline the batch nodes run first, so they cannot read a stream of the same pipeline.
A stream whose `input` (or a `lookup`) names what another node writes starts after it —
no `after`; a pipeline whose stream looks up another pipeline's tables runs that one first.
`ducta check` warns when an inline `path` is a catalog dataset's location, or another
stream's inline sink (name the table in the catalog instead).

```yaml
# pipelines/events.yaml
type: streaming
requires_dates: false
nodes:
  clean_events:
    kind: stream
    run: pipelines.transforms:clean_events  # fn(df) or fn(df, params)
    stream:
      input:
        format: kafka                       # kafka | kinesis | delta_stream | file_stream | rate | socket
        options:
          kafka.bootstrap.servers: broker:9092
          subscribe: events
      params: {min_amount: 0.0}             # handed to the node's run function
      output:
        format: delta
        path: ${paths.output}/${env}/silver/events
      streaming:
        checkpoint_location: ${paths.output}/${env}/_ckpt
        output_mode: append                 # append | update | complete
        trigger: {type: processing_time, interval: 10 seconds}
        watermark: {column: event_time, delay: 10 minutes}
```

A `file_stream` input needs `file_format` and a `schema`
(`schema: event_id STRING, amount DOUBLE, ts TIMESTAMP`); `ducta stream plan` reports one
without it as an error.

A `kafka` input with `parse_json: true` and `json_schema` (or a kafka catalog dataset with
a `schema`) gets the message as columns plus `key`, `timestamp`, `topic`, `partition`,
`offset` (a message field of the same name wins). `on_malformed`: `quarantine` (default; the raw message lands in the node's
quarantine under `_ducta_malformed`, so the sink must be delta/parquet/json/csv), `fail`
(stop the query), `keep` (NULL fields). A kafka sink without a `value` column sends each
row as JSON.

**Where keys go:** how the query runs (`checkpoint_location`, `trigger`,
`output_mode`, `query_name`, `watermark`) belongs in `streaming:`. The same key beside
`input` or inside `output` is an error.

**One checkpoint per node and per environment.** Build paths and checkpoints from
`${paths.output}` and `${env}`; two environments sharing a checkpoint share state.

Triggers: `processing_time` (with `interval`), `once`, `available_now`, `continuous`,
`adaptive` (starts from the batch durations the previous run journaled).
Default: `processing_time` every 10 seconds, `append`. Sinks: `delta`, `parquet`, `json`,
`csv`, `kafka`, `console`, `memory`.

`checkpoint_location` is a **base**: the checkpoint is `<base>/<pipeline>/<node>`. A
`delta_stream` input streams appended data; `options: {readChangeFeed: true}` streams the
change feed (and only then does `auto_enable_cdf` turn it on for the table).

## Merge, quarantine and quality per batch

Any of `output.mode: merge`, `stream.quarantine` or the node's `quality:` makes each
micro-batch run like a small batch (through `foreachBatch`):

```yaml
    stream:
      output:
        format: delta                 # merge needs delta; the path also takes parquet/json/csv
        path: ${paths.output}/${env}/silver/orders
        mode: merge
        merge: {keys: [order_id], dedupe_order_by: updated_at}
      quarantine:
        reject_when: "order_id IS NULL OR amount < 0"   # SQL over one row
    quality:
      checks: {row_count: {min: 1}}
      gate: {max_errors: 0}
```

Order: rows matching `reject_when` go to quarantine → checks run on the rest → a
blocking gate sends the **whole batch** to quarantine (the stream continues) → the rest
is appended or merged. Quarantine defaults to
`<output_path>/<env>/quarantine/<pipeline>/<node>`, in the sink's format, with
`_ducta_reason` / `_ducta_batch_id` / `_ducta_run_id` / `_ducta_quarantined_at`.
Writes are idempotent per batch: Delta by its transaction ids, parquet/JSON/CSV through
`<sink>/_ducta_staging/` and a marker in `<sink>/_ducta_batches/` (a re-run batch is
never written twice). Without `dedupe_order_by` a merge batch with a repeated key fails.
Checks that cannot run (a misspelled `severity`…) stop the query. `console`, `memory` and
`kafka` sinks cannot use this path. A `type: hybrid` run's certificate is sealed when its
stream phase ends, and includes its stream nodes.

Every run journals itself under `<output_path>/<env>/.ducta/streams/<pipeline>/<run_id>/`
(`run.json`, `batches.jsonl`; a dead process reads as `interrupted`) and gets a Run
Certificate when it ends. Ducta sends no alerts: ducta-server's `alerts:` rules may name
`stream_failed`, `stream_stalled` and `stream_quarantine`, raised while it runs.

## Transforms

```python
# pipelines/transforms.py
from pyspark.sql import DataFrame, functions as F

def clean_events(df: DataFrame, params: dict) -> DataFrame:
    return df.filter(F.col("amount") >= params.get("min_amount", 0))
```

The node's `run: module:function` is imported when the query starts: nothing to
register, and `ducta check` / `stream plan` report one that cannot be imported. It is
called `fn(df)` or `fn(df, params)` with `stream.params` (and lookups), never with dates.
`stream.transform: {key, module, params}` (not both) still names a registered transform:
modules are imported from its `module`, `settings.streaming_transform_modules` or
`ducta stream run --transforms-module`, and their `register_transforms(registry)` runs.
Omit both to copy the stream as-is; add `model:` (as in [mlops](mlops.md)) to
score each micro-batch.

## Aggregations and joins

- A sink takes only some `streaming.output_mode`s (checked by `stream plan`):
  parquet/json/csv `append`; delta/memory `append`, `complete`; kafka/console all; any
  node with merge/quarantine/quality all. Running totals in a table: `output_mode: update`
  + `output: {format: delta, mode: merge, merge: {keys: [<grouping columns>]}}`.
- A stateful node (watermark, aggregation) should set `streaming.shuffle_partitions`: the
  first run fixes it in the checkpoint for good (`stream plan` warns).
- `continuous` writes only to kafka/console/memory, without micro-batches or watermarks.
- Joins go in the transform. Stream-static: name the static side in
  `stream.lookups: {customers: silver.crm.customers}` and read it with
  `ducta.stream.read_lookup(df.sparkSession, params["customers"])` (a catalog name, so
  Ducta connects it and orders the two; never a hand-written path in `params`). Stream-stream:
  `df.sparkSession.readStream` with its own `withWatermark` and a time bound in the join
  condition (stream-stream). The node still declares one `input`; its `sources` in the
  status list both.
- Status and journal carry `watermark`, `state_rows`, `state_memory_bytes`,
  `late_rows_dropped`, `source_lag`: a growing `state_rows` = watermark stuck; a growing
  `source_lag` = the node cannot keep up.

## Running

```bash
ducta stream plan --pipeline events --env dev  # what it would do, no Spark; non-zero on errors
ducta stream run --pipeline events --env dev   # runs until the queries end, or Ctrl+C
```

The queries live in the command's process, so it keeps running while they do (also while
a node waits to be restarted); Ctrl+C stops them gracefully. `ducta start --pipeline events`
behaves the same. Stopping ends a stream normally: Ctrl+C exits 0, SIGTERM 143, and the
certificate says `success` with its nodes (`--mode sync` too) — unless a node had failed
for good (exit 4, certificate `failed`, status `partial_failure`, `!` in `stream status`). A stream holds the run lock on its sinks until it ends: running the same stream
twice exits 7.
While it runs, `stream run` prints a small table (node, state, rows/s, batch) every 30 s
(`DUCTA_STREAM_REPORT_SECONDS`) and when a node changes state, and a summary when it ends; `idle` is a quiet source, `stalled` a query reporting nothing, `restarting` a query that
failed and is started again from its checkpoint (`streaming_restart_max_attempts`, default
3, backoff `streaming_restart_backoff_seconds` 10 s doubling; 0 attempts = off). A failure
a restart cannot fix (state vs logic mismatch, merge duplicates, config/analysis error) is
not restarted: "failed (not restarted: …)" plus what to do.
`ducta stream reset -p events [--node n] [--dry-run] [--yes]` removes the checkpoints
(and a parquet/json/csv sink's `_spark_metadata`) so nodes start from scratch; it keeps data,
quarantine and journal, and refuses while the pipeline runs.
`ducta stream status [-p events]` lists the latest runs from the journal (no Spark, any
process): running with its pid, stopped, failed or interrupted, batches and rows per node.
A CLI stream stops with Ctrl+C or SIGTERM where it runs (`stream stop` was removed). With
`settings.fail_on_error: true` (default) a node that fails for good stops the whole stream,
exit 4; `false` keeps the other nodes running. A stream that must outlive a terminal is started from the web server of ducta-server (`ducta-server ui`, or
`POST .../pipelines/{name}/execute`): `GET /api/executions/{id}/streaming` shows it,
`POST /api/executions/{id}/cancel` stops it.

**Backfills and CI:** a terminating trigger (`once`, `available_now`) plus `--mode sync`
turns a stream into a batch job. Switch it per environment:

```yaml
environments:
  sandbox:
    pipelines.events.nodes.clean_events.stream.streaming.trigger: {type: available_now}
```

## Common problems

| Symptom | Fix |
|---|---|
| `check`/`stream plan`: "run 'm:f' could not be imported" | the node's `run` names a module or function that does not exist: fix the path (a module is imported from the project root) |
| stream exits 4 while other nodes were fine | a node failed for good and `settings.fail_on_error` is true: fix that node, or set `fail_on_error: false` to keep the others running |
| "checkpoint already in use" | another *running* query uses that checkpoint: give each node (and environment) its own |
| node `failed` with "gave up after N restart(s): ValueError: …" | the same input fails every time (a record the transform cannot handle): make the transform handle it (`quarantine.reject_when` runs after the transform, so it cannot catch it); the next run resumes from the checkpoint |
| `stream plan`: "sink does not support output_mode" | see "Aggregations and joins": use merge into delta for `update` |
| run ends `partial_failure` / exit code 4 | a node did not start or was skipped behind a failed one: see `failed_nodes` / `skipped_nodes` in the status |
| transform not found | the module is not imported or does not call `registry.register` with that key |
| `trigger` / `checkpoint_location` "not allowed here" | move it under `stream.streaming` |
| node `failed (not restarted …)` with `StateSchemaNotCompatible` | the node's stateful logic changed: `ducta stream reset -p <pipeline> --node <node>`, then run again |
| "`…/_spark_metadata` is left from Spark's own sink" at start | the node now writes per micro-batch (quarantine, quality, merge, Kafka `on_malformed: quarantine`): `ducta stream reset -p <p> --node <n>` (data stays) |
| sink rows with all-NULL fields from Kafka | old behaviour (`on_malformed: keep`); default `quarantine` sends them to the quarantine |
| `ducta stream status` lists nothing | no run of that pipeline wrote a journal in this env (`-e`): check `-p` and `-e`; a server-run stream: `GET /api/executions/{id}/streaming` |
| scoring a stream fails on Java 21 | streaming model scoring needs Arrow: use JDK 17 |
| a batch fails with "appear more than once in the incoming batch" | merge keys repeat within a batch: add `merge.dedupe_order_by` |
| rows missing from the sink | look in the quarantine table: `_ducta_reason` says which rule or gate set them aside |
