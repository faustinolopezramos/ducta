Streaming Engine
================

Ducta runs Spark Structured Streaming pipelines from the same project files as
batch ones: a pipeline with ``type: streaming`` whose nodes are
``kind: stream``. You declare the source, the sink, the trigger and the
checkpoint; your Python is a transform function.

- **Sources**: Kafka, Kinesis (Spark ships no Kinesis source: add a connector),
  Delta tables (appended data, or their change data feed) and file streams on
  local or cloud storage; ``rate`` and ``socket`` for trying a pipeline without
  an external system.
- **Sinks**: Delta, Parquet, JSON, CSV, Kafka, ``console`` and ``memory`` (the
  last two for debugging).
- **Checkpoints** per node, reserved atomically so two queries can never share
  one.
- **Terminating triggers** turn a streaming pipeline into a self-contained
  batch job for backfills and CI.

A stream node
-------------

``input`` and ``output`` below are inline. Either can instead be a catalog
dataset's name (``output: silver.shop.events``), which connects the stream to
the nodes that read or write that dataset — see :ref:`connecting-nodes`. The
pipeline's ``type`` can be left out: it is deduced from its nodes.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/events.toml
         type = "streaming"
         requires_dates = false

         [nodes.clean_events]
         kind = "stream"

         [nodes.clean_events.stream.input]
         format = "kafka"

         [nodes.clean_events.stream.input.options]
         "kafka.bootstrap.servers" = "broker:9092"
         subscribe = "events"

         [nodes.clean_events.stream.transform]
         key = "clean_events"
         module = "pipelines.transforms"

         [nodes.clean_events.stream.transform.params]
         min_amount = 0.0

         [nodes.clean_events.stream.output]
         format = "delta"
         path = "${paths.output}/${env}/silver/events"

         [nodes.clean_events.stream.streaming]
         checkpoint_location = "${paths.output}/${env}/_ckpt"
         output_mode = "append"

         [nodes.clean_events.stream.streaming.trigger]
         type = "processing_time"
         interval = "10 seconds"

         [nodes.clean_events.stream.streaming.watermark]
         column = "event_time"
         delay = "10 minutes"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/events.yaml
         type: streaming
         requires_dates: false
         nodes:
           clean_events:
             kind: stream
             run: pipelines.transforms:clean_events   # fn(df) or fn(df, params)
             stream:
               params: {min_amount: 0.0}
               input:
                 format: kafka
                 options:
                   kafka.bootstrap.servers: broker:9092
                   subscribe: events
               output:
                 format: delta
                 path: ${paths.output}/${env}/silver/events
               streaming:
                 checkpoint_location: ${paths.output}/${env}/_ckpt
                 output_mode: append               # append | update | complete
                 trigger: {type: processing_time, interval: 10 seconds}
                 watermark: {column: event_time, delay: 10 minutes}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "type": "streaming",
           "requires_dates": false,
           "nodes": {
             "clean_events": {
               "kind": "stream",
               "stream": {
                 "input": {
                   "format": "kafka",
                   "options": {
                     "kafka.bootstrap.servers": "broker:9092",
                     "subscribe": "events"
                   }
                 },
                 "transform": {
                   "key": "clean_events",
                   "module": "pipelines.transforms",
                   "params": {
                     "min_amount": 0.0
                   }
                 },
                 "output": {
                   "format": "delta",
                   "path": "${paths.output}/${env}/silver/events"
                 },
                 "streaming": {
                   "checkpoint_location": "${paths.output}/${env}/_ckpt",
                   "output_mode": "append",
                   "trigger": {
                     "type": "processing_time",
                     "interval": "10 seconds"
                   },
                   "watermark": {
                     "column": "event_time",
                     "delay": "10 minutes"
                   }
                 }
               }
             }
           }
         }

.. list-table::
   :widths: 26 74
   :header-rows: 1

   * - Key (under ``stream``)
     - Meaning
   * - ``input``
     - The source: ``format`` (``kafka``, ``kinesis``, ``delta_stream``,
       ``file_stream`` with ``file_format``, ``rate``, ``socket``), ``options``
       passed to Spark, and for file streams a ``schema`` (a DDL string such as
       ``"id INT, ts TIMESTAMP"``). A stream cannot infer it: ``ducta stream plan``
       reports a ``file_stream`` without one as an error (unless
       ``settings.spark_config`` turns ``spark.sql.streaming.schemaInference`` on;
       ``text`` files need none). At run time a session or cluster whose own conf
       turns it on starts anyway. A ``kafka`` source with ``parse_json: true`` and a
       ``json_schema`` (a DDL string) parses the message ``value`` into columns, next
       to ``key`` (as a string), ``timestamp``, ``topic``, ``partition``, ``offset``
       (and ``headers`` with ``includeHeaders``); a message field named like one of
       those wins, and that Kafka column is left out. A kafka catalog dataset with a
       ``schema`` is parsed this way. ``on_malformed`` says what happens to a
       message that is not JSON or holds a value of the wrong type:
       ``quarantine`` (default) writes it whole, in ``_ducta_malformed``, to the
       node's quarantine (so the node is written per micro-batch, and its sink must
       be one of those, see below); ``fail`` stops the query on it; ``keep`` writes
       it with the fields it could not read as NULL. Without a valid
       ``json_schema`` the raw Kafka columns are kept and a warning is logged. A ``delta_stream
       streams the table's appended data; set ``options: {readChangeFeed: true}`` to
       stream its change data feed instead (``auto_enable_cdf``, on by default,
       then turns the feed on for a table without it — Ducta never alters a table
       it only reads).
   * - ``params``
     - Handed to the node's ``run: module:function`` (on the node, beside
       ``kind``) as its ``params``. Omit ``run`` to copy the stream as-is (or,
       with ``model``, to score it).
   * - ``transform``
     - Instead of ``run``: a registered transform, ``key``, optional ``module``
       to import first (its ``register_transforms`` runs) and ``params`` passed
       to it.
   * - ``model``
     - A registered model to score each micro-batch with — the same block as a
       serving node's (see :doc:`mlops`). Applied by the built-in scorer, or
       handed to a transform that takes an ``ml_context`` parameter. Resolved when
       the query starts; a restart resolves it again.
   * - ``output``
     - The sink: ``format`` (``delta``, ``parquet``, ``json``, ``csv``, ``kafka``,
       ``console``, ``memory``), ``path``, ``options`` and, for the file and Delta
       sinks, ``partitionBy`` (a column name or a list of them). A ``kafka`` sink
       sends the ``value`` column; when the node's output has none, each row is
       sent as the JSON of its columns (``key``, ``topic``, ``partition`` and
       ``headers`` stay Kafka's own).
   * - ``streaming``
     - ``checkpoint_location``, ``output_mode``, ``trigger`` and
       ``watermark``. Omitted keys default to a ``processing_time`` trigger
       every 10 seconds and ``append``.

Triggers: ``processing_time`` (with ``interval``), ``once``,
``available_now``, ``continuous`` and ``adaptive``. A running query's interval is
fixed by Spark, so ``adaptive`` picks the interval *at start*: about 1.5 times the
average batch duration that earlier runs of the same node measured **in the same
process** (clamped between 1 second and ``streaming_adaptive_max_interval_seconds``,
60 by default), or ``streaming_adaptive_base_interval`` (5 seconds) when there is
no history yet.

``checkpoint_location`` is a **base directory**: the checkpoint of a node is
``<checkpoint_location>/<pipeline>/<node>``. Pointing it at the directory of an
existing Spark checkpoint therefore starts from scratch; point it at the parent
the old checkpoint lives under, or move the old one into that layout.

Node-level keys (``description``, ``after``, ``metadata``…) work as on any
node. A stream node's ``quality`` runs on every micro-batch (see `Merge, quarantine and
quality`_); ``input_checks`` and the input datasets' contracts do not, and preflight
warns about them. Stream nodes that depend on each other start in order: one whose
``input`` names the dataset another writes starts after it, with no ``after``. Name the
table they share in the catalog rather than repeating its path in both: two streams
connected only by a path are not ordered, and ``ducta check`` says so.

.. important::
   **Keep data and checkpoints apart per environment.** Build ``path`` and
   ``checkpoint_location`` from ``${paths.output}`` and ``${env}`` as above.
   Two environments sharing a checkpoint share streaming state: a sandbox run
   would corrupt dev's progress.

Transforms
----------

A transform takes the streaming DataFrame and the node's ``params`` and returns
a DataFrame. The node names it as a batch node does, ``run: module:function``,
and ``stream.params`` reach it as ``params``:

.. code-block:: python

   # pipelines/transforms.py
   from pyspark.sql import DataFrame, functions as F


   def clean_events(df: DataFrame, params: dict) -> DataFrame:
       return df.filter(F.col("amount") >= params.get("min_amount", 0)).withColumn(
           "ingested_at", F.current_timestamp()
       )

Nothing needs registering: the function is imported when the query starts, and
``ducta check`` / ``ducta stream plan`` report one that cannot be imported.
A node has ``run`` or ``stream.transform``, not both.

``stream.transform: {key, module, params}`` still names a transform from a
registry: Ducta calls ``register_transforms(registry)`` of every module named in
the transform's ``module``, in ``settings.streaming_transform_modules``, or passed
with ``ducta stream run --transforms-module``, and looks the ``key`` up there.

Merge, quarantine and quality
-----------------------------

A stream node can treat each micro-batch like a small batch run. Any of
``output.mode: merge``, ``quarantine`` or ``quality`` makes Ducta write the
node through ``foreachBatch``; a node with none of them keeps Spark's own sink.

.. code-block:: yaml

   orders_silver:
     kind: stream
     stream:
       input: {format: kafka, options: {kafka.bootstrap.servers: localhost:9092, subscribe: orders}}
       output:
         format: delta
         path: ${paths.output}/${env}/silver/orders
         mode: merge                         # append (default) | merge
         merge: {keys: [order_id], dedupe_order_by: updated_at}
       quarantine:
         reject_when: "order_id IS NULL OR amount < 0"
       streaming:
         checkpoint_location: ${paths.output}/${env}/_ckpt
         trigger: 30 seconds
     quality:
       checks: {row_count: {min: 1}}
       gate: {max_errors: 0}

Each batch goes through these steps, in order:

1. **Rows matching** ``quarantine.reject_when`` (a SQL predicate over one row)
   are set aside with ``_ducta_reason``, ``_ducta_batch_id``, ``_ducta_run_id``
   and ``_ducta_quarantined_at``.
2. **The node's quality checks** run on the remaining rows. When the gate
   blocks, the **whole batch** goes to quarantine instead of the sink, and the
   stream carries on. That holds for any blocking ``gate.on_fail``
   (``skip_downstream``, ``stop_all``); with ``warn_only`` the batch is written
   and the failure logged. Input contracts (``sanity_checks``) do not run on
   stream nodes.
3. **What passed** is appended or merged into the sink.

``merge`` takes the catalog's merge block (``keys``, ``when_matched``,
``when_not_matched``, ``delete_when``, ``schema_evolution``, ``dedupe_order_by``) and
needs a Delta sink. ``dedupe_order_by`` keeps one row per key, the latest by that
column (in a catalog dataset's ``write.merge`` too, for batch writes as well);
without it, a batch that repeats a key fails the query, and is not restarted.
``ducta stream plan`` warns about an ``append`` stream merging without it (an
``update`` aggregation already gives one row per key).

Quarantined rows go to ``quarantine.path``, by default
``<output_path>/<environment>/quarantine/<pipeline>/<node>``, in the sink's format.
The micro-batch path writes ``delta``, ``parquet``, ``json`` and ``csv`` sinks.
A parquet, JSON or CSV folder that still has the ``_spark_metadata`` log of Spark's
own sink (the node gained merge, quarantine or quality, or a Kafka source that
quarantines) is refused at start: Spark readers of the folder would skip every new
file. ``ducta stream reset`` removes that log; the data stays.

**Writes are idempotent per batch.** Spark runs a batch again, with the same id,
when the query failed before committing it. A Delta append tagged with the query's
id and the batch id is skipped the second time, and a merge is an upsert. A
parquet, JSON or CSV batch is written to ``<sink>/_ducta_staging/`` and moved into
the sink under a name carrying the query and the batch; a marker in
``<sink>/_ducta_batches/`` records it, so a batch already published is skipped and
one interrupted half-way is redone whole — the guarantee Spark's own file sink gives,
kept when quality or quarantine is added. Spark's readers skip both ``_`` folders.
(On Spark Connect there is no JVM to move files with: a warning says a re-run batch
may be written twice.)

A passing batch's quality report is kept one time in
``settings.streaming_quality_report_every`` (default 100); every failing batch's
report is kept. The baseline is saved from the first batch that passes, and a local
JSON history gets every batch (a parquet/Delta history keeps the reports' pace: each
append is a Spark job). Checks that cannot run at all — a misspelled ``severity``, a
broken gate, an unknown profile — stop the query instead of letting the batch through
unchecked.

Aggregations and output modes
-----------------------------

A node that aggregates (``groupBy`` with a window, ``dropDuplicates`` with a
watermark) keeps **state**: Spark holds each open window until the watermark passes
it. Which ``streaming.output_mode`` a sink takes is Spark's rule, and Ducta checks it
before the query starts (``ducta stream plan`` reports it as an error):

.. list-table::
   :header-rows: 1

   * - Sink
     - Output modes
   * - ``parquet``, ``json``, ``csv``
     - ``append`` (a window is written once, when the watermark closes it)
   * - ``delta``, ``memory``
     - ``append``, ``complete``
   * - ``kafka``, ``console``
     - ``append``, ``update``, ``complete``
   * - any sink with ``merge``, ``quarantine`` or ``quality``
     - all three (written per micro-batch)

To keep a table of running totals up to date (each batch upserts the windows or
keys it changed), use ``output_mode: update`` with a Delta ``merge`` on the
grouping columns:

.. code-block:: yaml

   orders_per_minute:
     kind: stream
     run: pipelines.transforms:count_per_minute
     stream:
       input: {format: kafka, options: {kafka.bootstrap.servers: localhost:9092, subscribe: orders}}
       output:
         format: delta
         path: ${paths.output}/${env}/gold/orders_per_minute
         mode: merge
         merge: {keys: [window_start, region]}
       streaming:
         output_mode: update
         watermark: {column: event_time, delay: 10 minutes}
         shuffle_partitions: 16

**Set** ``shuffle_partitions`` **on a stateful node.** Spark fixes the state's
partition count in the checkpoint on the first run and ignores later changes; the
default is twice the cores of the machine that ran first, so a laptop run would pin
a production query to it. ``ducta stream plan`` warns about a stateful node without
it (``streaming.shuffle_partitions`` or ``settings.streaming_shuffle_partitions``).

The ``continuous`` trigger writes only to ``kafka``, ``console`` and ``memory``, and
runs neither micro-batches (merge, quarantine, quality) nor event-time state; Ducta
rejects those combinations.

**What the state looks like while it runs.** For every node, the status
(``StreamingPipelineManager.get_pipeline_status``, the server's
``GET /executions/{id}/streaming``) and each journal line carry what Spark reports:
``watermark``, ``state_rows`` and ``state_memory_bytes`` (rows and bytes held in
state), ``late_rows_dropped`` (rows that arrived after the watermark and were
discarded), ``source_lag`` (Kafka offsets, or Delta files, not read yet) and
``sources`` (what the query reads). A node's journal summary, and so its
certificate entry, keeps the last state and the total of late rows. A growing
``state_rows`` means the watermark is not advancing; a growing ``source_lag`` means
the node cannot keep up with its input.

Joins
-----

A node declares one ``input``. A join is written in its transform. For a
**stream-static** join, name the static side in the node's ``lookups`` — catalog
datasets, like any other input:

.. code-block:: yaml

   # pipelines/live.orders.yaml
   requires_dates: false
   nodes:
     enrich_orders:
       kind: stream
       run: pipelines.transforms:enrich_orders
       stream:
         input: bronze.shop.orders
         output: silver.shop.orders_enriched
         lookups:
           customers: silver.crm.customers

Each lookup reaches the transform as ``params["customers"]`` — the dataset's name,
format and (expanded) path from the catalog — and ``ducta.stream.read_lookup``
reads it. Call it inside the transform: the table is read again on every
micro-batch (Delta: its latest version), so a refreshed dimension is picked up
without a restart. Because the dataset is named, Ducta connects the
stream with the node that writes it (in a ``hybrid`` pipeline that batch node
runs first, with no ``after``; in another pipeline, ``ducta start`` runs that
pipeline first), and ``ducta stream plan`` lists it
(``looks up silver.crm.customers (delta …)``). A lookup is not a stream: a
``kafka`` dataset is refused. Below, the transform of that node, and a
stream-stream join, which reads its other side itself:

.. code-block:: python

   from pyspark.sql import functions as F
   from ducta.stream import read_lookup

   def enrich_orders(df, params):
       customers = read_lookup(df.sparkSession, params["customers"])
       return df.join(customers, "customer_id", "left")

   def match_payments(df, params):
       # Stream-stream: a watermark on both sides and a time bound in the condition,
       # or Spark keeps both sides in state for ever.
       payments = (
           df.sparkSession.readStream.format("kafka")
           .option("kafka.bootstrap.servers", params["servers"])
           .option("subscribe", "payments")
           .load()
           .select(F.from_json(F.col("value").cast("string"), params["schema"]).alias("p"))
           .select("p.*")
           .withWatermark("paid_at", "15 minutes")
       )
       return df.join(
           payments,
           F.expr("order_id = payment_order_id AND "
                  "paid_at BETWEEN created_at AND created_at + interval 1 hour"),
       )

The node's own ``streaming.watermark`` applies to its declared input (``created_at``
above); the other side sets its own in the transform. One checkpoint covers both
sources. The node's ``sources`` (status and journal) lists what Spark really reads,
so a join shows two sources where the node declares one. Options a transform passes
to a reader (broker credentials) come from ``params`` or the environment: they are
not read from the node's ``input``.

Running
-------

.. code-block:: bash

   ducta stream plan --pipeline events --env dev    # what it would do; starts nothing
   ducta stream run --pipeline events --env dev     # runs until the queries end, or Ctrl+C

The queries run inside the command's process, so the command keeps running while
they do: Ctrl+C stops them gracefully, and with a terminating trigger (below) it
ends on its own. ``--mode sync`` waits inside the engine instead of reporting
status. ``ducta start --pipeline events`` behaves the same way, and a ``hybrid``
pipeline mixes batch and stream nodes.

A streaming run waits as long as its queries run: ``execution_timeout_seconds``
bounds batch work, not a stream. The pipeline's ``status`` is ``running`` while
every node is up, ``partial_failure`` when a node failed to start, was skipped
behind a failed one, or reported no progress for longer than three trigger
intervals (at least 5 minutes), ``failed`` when no node started, and ``completed``
only when every node started and every query ended cleanly. The command exits
non-zero when a node did not start or a query failed. While a node waits out its
restart backoff (below) the command keeps waiting too: the run has not ended.

Stopping is how a running stream ends: Ctrl+C exits ``0`` and SIGTERM (``docker
stop``, Kubernetes) exits ``143``, and the certificate says ``success``, with each
node's state and totals, in ``--mode async`` and ``--mode sync`` alike — unless a
node had failed for good (it did not start, or gave up after its restarts), which
makes the run ``failed`` and the exit code ``4``. A stream run holds the run lock
on what its nodes write (their ``path``, else their topic or table) until it ends,
so a second run of the same stream exits ``7``; stream pipelines that write
different places run side by side. In a ``hybrid`` pipeline the lock and the
certificate wait for the stream phase, and a stream phase that fails fails the
run (exit ``4``).

In the web app a streaming pipeline has **Start stream** / **Stop stream** instead of
Run / Stop. While it runs, the top bar says how many queries are up and how many rows
per second they process, each stream node on the canvas shows its query (a dot and its
throughput; ``idle`` for a quiet source, ``stalled`` for a query that reports nothing,
``failed`` with its error), and the logs panel shows one row per node: how it is, said
in words, and its rate and trend. Click a row for what it reads and writes, its trigger
and its checkpoint. A failed or hung node has a **Restart** button on its row (for a
healthy one it is inside the detail) that restarts that query from its checkpoint
(``POST /api/executions/{id}/streaming/{stream_execution_id}/nodes/{node}/restart``,
needs ``execution.write``).

To keep a stream running without a terminal, start it from the server (``ducta
ui``, or ``POST .../pipelines/{name}/execute``): ``GET
/api/executions/{id}/streaming`` shows its queries and ``POST
/api/executions/{id}/cancel`` stops it.

``ducta stream status [-p events]`` lists the latest runs of each stream from their
journal, without Spark: whether each is running (and its pid), stopped, failed or
interrupted, and the batches and rows of each node, whichever terminal or process
started it. A stream run from the CLI is stopped with Ctrl+C (or SIGTERM) where it
runs; there is no ``stop`` subcommand any more, because it only ever saw its own process.

With ``settings.fail_on_error: true`` (the default) a node that fails for good — it
never started, or gave up restarting — stops the whole stream: the other queries
stop gracefully, the closing summary prints and the command exits 4 with a
``failed`` certificate. The run's status stays ``partial_failure`` (not a clean
``stopped``), so ``ducta stream status`` marks it with ``!``. ``false`` keeps the other nodes running until Ctrl+C.

Streaming settings
~~~~~~~~~~~~~~~~~~

Under ``settings`` (or an environment's ``settings``). The restart, health,
alert, adaptive-trigger and quality-report settings are described where they
apply below; these are the rest:

.. list-table::
   :widths: 38 62
   :header-rows: 1

   * - Setting
     - Effect (default)
   * - ``max_streaming_pipelines``
     - Streaming pipelines one process runs at the same time (5).
   * - ``checkpoints_base``
     - Base folder for the checkpoints of nodes that set no
       ``checkpoint_location`` (``<paths.output>/<env>/streaming_checkpoints``). It is
       scoped by environment even if you do not write ``${env}`` in it.
   * - ``streaming_node_start_retries`` / ``streaming_node_start_retry_delay_seconds``
     - Attempts to start a node's query, and seconds between them (45 and 2).
       This is what rides out a Delta table that is not initialised yet.
   * - ``streaming_node_start_parallelism``
     - Nodes of one wave started at the same time (8).
   * - ``streaming_status_cache_ttl_seconds``
     - How long a status snapshot is reused before Spark is asked again (2).
   * - ``streaming_disable_backpressure_defaults``
     - ``false`` (default): a source that sets no rate limit gets Ducta's
       (``maxFilesPerTrigger``, ``maxOffsetsPerTrigger``) so a large backlog is
       read in steps. ``true`` leaves every source as you wrote it.
   * - ``stream_journal_dir``
     - Where runs are journaled (``<paths.output>/<env>/.ducta/streams``).

A ``kafka`` source or sink needs Spark's Kafka connector, and a ``delta`` /
``delta_stream`` one needs Delta Lake. A **local** session gets both on its own, built
for the installed PySpark (``spark-sql-kafka-0-10_2.13:4.2.0`` on PySpark 4.2.0,
``_2.12:3.5.x`` on 3.5): there is nothing to pin, and the same project runs on Spark 3.5
and 4. A ``spark.jars.packages`` of your own is added to them, not replaced, and your
own Delta or Kafka coordinate (a mirror, another build) is used instead of Ducta's.
**Without internet**, give the connector as a file in ``spark.jars`` (or in PySpark's own
``jars`` folder) and it is not downloaded; ``spark.jars.packages: ""`` downloads nothing.
On a cluster (Databricks, ``distributed``) the connectors are the cluster's: without
Kafka the first start fails with ``Failed to find data source: kafka`` and the message
names the coordinate for that Spark.

Terminating runs (backfills and CI)
-----------------------------------

With a terminating trigger (``once`` or ``available_now``) the queries process
whatever is available and stop, and the command returns when they finish — a
streaming pipeline behaves like a batch job, which
suits backfills, local runs and CI. Switch the trigger for one environment only:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # ducta.toml
         version = 2
         project = "events"

         [paths]
         input = "data"
         output = "data"

         [environments.sandbox."pipelines.events.nodes.clean_events.stream.streaming.trigger"]
         type = "available_now"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: events
         paths: {input: data, output: data}
         environments:
           sandbox:
             pipelines.events.nodes.clean_events.stream.streaming.trigger:
               type: available_now

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "version": 2,
           "project": "events",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "environments": {
             "sandbox": {
               "pipelines.events.nodes.clean_events.stream.streaming.trigger": {
                 "type": "available_now"
               }
             }
           }
         }

The ``streaming_basic`` template (``ducta init project --type streaming``)
reads a file stream, applies the silver node's ``run`` function and writes Parquet. Its two
tables are catalog datasets, so the order between the nodes is deduced, and each
node checkpoints in its own folder with nothing to set; it runs out of the box on
local files.

Fault tolerance
---------------

- **Checkpoint reservation**: a query whose checkpoint another query already
  uses is rejected, instead of both corrupting it.
- **Exactly-once** end to end with idempotent sinks such as Delta Lake.
- **Retries** of transient start-up errors: a Delta table not initialised yet,
  and a ``file_stream`` folder that a node it depends on (``after``) has not
  written yet.
- **A node that ends can start again**: a query that failed or finished frees its
  checkpoint, so ``restart_node`` (and the next run) can start it again.
- **A query that fails while running is restarted**: after
  ``streaming_restart_backoff_seconds`` (default 10), doubled for each next attempt
  up to 300 seconds, at most ``streaming_restart_max_attempts`` times (default 3; 0
  turns it off). It resumes from its checkpoint, so nothing is lost or read twice.
  Meanwhile the node reads ``restarting`` and the run stays up. A failure that comes
  back every time (a record a transform cannot handle) ends in ``failed_nodes`` as
  ``gave up after N restart(s): <error>``, with the ``stream_failed`` alert. Each
  restart is a ``restart`` line in the journal and a ``stream_restarted`` event; a
  query that then runs ten minutes without failing starts its count again. A stop
  cancels a scheduled restart, and a query that ends cleanly (``once``,
  ``available_now``) is not restarted. Nor is a failure a restart cannot fix — a
  state that no longer matches the node's logic, a merge batch with a repeated key,
  a configuration or analysis error, a ``on_malformed: fail`` message: the node
  fails at once as ``failed (not restarted: the same error would repeat): <error>``,
  with what to do when there is one thing to do.
- **Starting over**: ``ducta stream reset -p <pipeline> [--node <node>]`` removes
  each node's checkpoint, and the ``_spark_metadata`` batch log of a parquet, JSON
  or CSV sink (without it Spark would skip the new query's batches as already
  written, or never list a micro-batch node's new files).
  Use it after changing a stateful node's logic, or to reprocess a source from the
  start. It shows what it removes and asks first (``--yes`` skips the question,
  ``--dry-run`` removes nothing), refuses while a run of the pipeline is alive, and
  keeps the data, the quarantine and the journal; old files of a native file sink
  are no longer in its log, so Spark readers ignore them. Cloud paths are listed
  for you to delete.
- **A failed terminating upstream stops its dependants**: nodes ordered ``after`` a
  ``once``/``available_now`` node that died are skipped, not started on its
  partial output.
- **Stopping during start-up leaves nothing running**: a query that finishes
  starting after its pipeline was stopped is stopped, not left running unseen.
- **A journal outlives the process**: every run writes
  ``<output_path>/<environment>/.ducta/streams/<pipeline>/<run_id>/``. That holds
  ``run.json`` (status, and each node's outcome at the end) and ``batches.jsonl``
  (one line per batch with data; rotated at 20 MB, the totals of dropped lines kept
  in ``carried.json`` so a long run's certificate counts every batch). The newest 50
  finished runs per pipeline are kept. A run whose process died reads as
  ``interrupted``. The ``adaptive`` trigger starts from the batch durations the
  previous run journaled.
- **Every run is certified**: an asynchronous run gets its run id when it starts
  and its Run Certificate when it ends. A stream node's entry carries its batches
  and its rows read, written and quarantined.
- **Stream health**: it is checked every ``streaming_health_interval_seconds``
  (default 30; 0 turns it off). Ducta sends no alerts: alert rules (``server.alerts``)
  belong to the platform that runs it.

From Python
-----------

``StreamingPipelineManager`` is the engine behind the CLI, for embedding in
your own service:

.. code-block:: python

   from ducta.console.execution import load_context
   from ducta.stream import StreamingPipelineManager

   context = load_context("path/to/project", env="dev")
   manager = StreamingPipelineManager(context)
   manager.query_manager.transformation_registry.register("clean_events", clean_events)

   exec_id = manager.start_pipeline("events", context.pipelines_config["events"])
   status = manager.get_pipeline_status(exec_id)
   metrics = manager.get_pipeline_metrics(exec_id)  # rates and a health_score

``max_concurrent_pipelines`` (constructor argument) caps how many streaming
pipelines one manager runs at once. Status snapshots do not include the
pipeline definition (it holds connector credentials);
``manager.running_pipeline_configs()`` returns the definitions of the live ones.

``manager.clear_pipeline_checkpoints("events")`` deletes the checkpoints of a pipeline
that is not running — the project default and every node's own
``checkpoint_location`` — and lists those on cloud storage under ``manual`` for
you to delete. To start nodes over, prefer ``ducta stream reset`` (or
``ducta.stream.reset.reset_targets`` + ``apply_reset``): it also removes a file
sink's ``_spark_metadata``, without which Spark skips the replayed batches.

Next steps
----------

- :doc:`tutorials/streaming` — build a streaming pipeline step by step
- :doc:`quality` — checks and gates, on the batch nodes that read a stream's output
