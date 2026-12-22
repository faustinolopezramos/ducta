Configuration Guide
===================

A Ducta project is three kinds of YAML file. You describe your datasets once,
your pipelines as the nodes that read and write them, and what differs between
environments — Ducta validates all of it before anything runs and reports every
mistake with its file and line.

.. code-block:: text

   my_project/
   ├── ducta.yaml            # project, paths, settings, per-environment overrides
   ├── catalog.yaml          # every dataset, once — read, written, or both
   ├── pipelines/
   │   ├── etl.yaml          # one pipeline per file: its nodes
   │   └── etl.py            # your transformations
   └── .ducta/schema/        # JSON Schemas for editor autocompletion

.. list-table::
   :widths: 24 76
   :header-rows: 1

   * - File
     - What it defines
   * - ``ducta.yaml``
     - ``version: 2``, the project name, ``paths`` (input/output base), engine
       ``settings``, and ``environments`` overrides.
   * - ``catalog.yaml``
     - Every dataset: format, location, how it is written, and the checks it
       must pass whenever a node reads it (its *contract*).
   * - ``pipelines/<name>.yaml``
     - One pipeline — the file name is the pipeline name — and its nodes.

``ducta init project --name my_project`` generates a
complete project; the sections below explain each file. A large project splits
its catalog by layer (``catalog/bronze.yaml``, ``catalog/silver.yaml``, …) and
keeps its quality profiles in ``quality/profiles.yaml`` and, when a pipeline's checks
outgrow its file, those checks in ``quality/pipelines/`` — see
:ref:`catalog-folder`, :ref:`profiles-file` and :doc:`quality` (*Checks in their own
files*). Commands find the project the way git finds a repository: from the
current directory (or ``--base-path``) upwards, the first directory holding a
``ducta.yaml`` with ``version: 2``, at its root or under ``config/``.

.. _recommended-path:

The recommended path
--------------------

Ducta accepts more than most projects need. Start here, and reach for the rest
(marked **Advanced** below) when a project asks for it:

1. **Start from** ``ducta init project`` **and write YAML.** TOML and JSON work the
   same (advanced: for teams that already standardise on them).
2. **Declare every dataset once in the catalog**, split by layer as it grows
   (``catalog/bronze.yaml``…). A three-part name (``silver.sales.orders``) needs no path.
3. **Connect nodes by dataset name only** — ``inputs``/``outputs`` for batch nodes,
   ``input``/``output``/``lookups`` for streams. Leave ``type`` out: Ducta deduces it.
   Use ``after`` only when no dataset connects two nodes.
4. **Put a contract** (``quality``) **on datasets you do not produce**, and checks with
   a ``gate`` on the outputs others depend on — in the node, or in
   ``quality/pipelines/<pipeline>.yaml`` once they outgrow it (one place per node).
5. **Keep differences in** ``environments``, as dotted overrides of what changes.
6. **Check before running**: ``ducta check``, then ``ducta config show`` (``--ml``,
   ``--quality``), ``ducta config explain`` and ``ducta config graph`` to see what will
   happen and why.

Advanced, and fine to ignore at first: TOML/JSON files, ``templates``/``extends``,
``defaults`` by glob, node templates, the settings under **Advanced**, and
``format_policy``.

Strict by design
----------------

Unknown keys are **errors**, never ignored (except inside a dataset's
``options``, which go to the reader as written). A typo does not silently change
behaviour; it stops the run with the file, the line and a suggestion:

.. code-block:: text

   Invalid project configuration (1 problem(s)):
     - pipelines/etl.yaml:10 pipelines/etl.nodes.daily.timout: unknown key 'timout' — did you mean 'timeout_seconds'?

Once every file parses, Ducta checks the references between them: every
dataset a node reads or writes is in the catalog, ``after:`` and ``depends_on``
name real nodes and pipelines, node names are unique, and each dataset resolves
to a location.

.. code-block:: text

   Invalid project configuration (2 problem(s)):
     - pipelines/etl.yaml:2 node 'clean' reads 'orders_rw', which is not in catalog.yaml (did you mean 'orders_raw'?)
     - pipelines/etl.yaml:6 node 'daily': after 'cleen' is not a node of pipeline 'etl' (did you mean 'clean'?)

Each stage reports every problem it finds, not just the first.
Data you want to keep with the project goes under ``metadata:`` (in
``ducta.yaml``, on datasets, pipelines and nodes). On datasets, pipelines and
nodes it is free-form except for the keys Ducta recognises and type-checks: ``owner`` (governance warnings),
``sla`` (``daily 06:00``, ``hourly`` or ``6h`` — late-pipeline alerts and
freshness), ``criticality`` (``low``/``medium``/``high``), ``docs`` (a URL),
``pii`` and ``tags`` (lists of text). The web app shows them, and the API server
masks the ``pii`` columns of a dataset's rows for roles without ``data.read.pii``
(the web app and its API are the separate ducta-server package).

ducta.yaml
----------

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # ducta.toml
         version = 2
         project = "sales"
         description = "Orders to daily revenue"

         [paths]
         input = "data"
         output = "data"

         [settings]
         max_parallel_nodes = 4
         evidence_level = "record"

         [settings.run_lock]
         backend = "local"

         [environments.prod]
         "pipelines.etl.nodes.clean.quality.gate.max_errors" = 0

         [environments.prod.settings]
         max_parallel_nodes = 16
         evidence_level = "signed"

         [environments.prod.paths]
         output = "s3://lake/prod"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: sales
         description: Orders to daily revenue
         paths: {input: data, output: data}
         settings:
           max_parallel_nodes: 4
           evidence_level: record
           run_lock: {backend: local}
         environments:
           prod:
             settings: {max_parallel_nodes: 16, evidence_level: signed}
             paths: {output: s3://lake/prod}
             pipelines.etl.nodes.clean.quality.gate.max_errors: 0

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "version": 2,
           "project": "sales",
           "description": "Orders to daily revenue",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "settings": {
             "max_parallel_nodes": 4,
             "evidence_level": "record",
             "run_lock": {
               "backend": "local"
             }
           },
           "environments": {
             "prod": {
               "settings": {
                 "max_parallel_nodes": 16,
                 "evidence_level": "signed"
               },
               "paths": {
                 "output": "s3://lake/prod"
               },
               "pipelines.etl.nodes.clean.quality.gate.max_errors": 0
             }
           }
         }

.. list-table::
   :widths: 22 78
   :header-rows: 1

   * - Key
     - Meaning
   * - ``version``
     - Always ``2``. Required.
   * - ``project``
     - The project's name. Required. MLflow names experiments after it, and it is
       part of the configuration a Run Certificate fingerprints.
   * - ``paths``
     - ``input`` and ``output``: the base directories or URIs your datasets
       live under. Required. Referenced from the catalog as ``${paths.input}``
       and ``${paths.output}``. Cloud URIs: ``s3://``, ``s3a://``, ``s3n://``,
       ``gs://``, ``abfs://``, ``abfss://``, ``wasb://``, ``wasbs://``,
       ``hdfs://`` and ``dbfs:/``. With a cloud ``output``, Ducta's own state
       (run certificates, chain state, run locks, stream journals) stays local in
       ``.ducta/<env>/…`` under the project, and ``ducta check`` says so;
       ``DUCTA_STORAGE_BACKEND`` keeps a shared copy of the certificates, and
       ``run_lock: {backend: storage}`` keeps the lock next to the data. Setting
       ``run_certificate_dir`` or ``chain.state_dir`` to a cloud URI is an error.
   * - ``settings``
     - Engine settings — see below.
   * - ``environments``
     - What changes per environment — see :ref:`environments`.
   * - ``defaults``
     - Values datasets, pipelines and nodes get unless they set their own:
       ``defaults.catalog`` (``{glob: dataset keys}``), ``defaults.node``,
       ``defaults.stream``. Precedence: project < pipeline < node < environment.
   * - ``governance``
     - ``warnings`` (each on by
       default; ``ducta check`` sums them up per kind and the web app's Problems panel
       lists each, neither fails on them): ``missing_owner`` — pipelines, and datasets that leave their
       pipeline (read by another one, or by none in the project), without
       ``metadata.owner``; ``missing_contract`` — outputs another pipeline reads with
       no quality block; ``pii`` — a ``metadata.pii`` column the dataset does not
       state (its ``schema`` or its contract's ``expected_columns``; a misspelt name
       masks nothing), and a dataset built from personal data that lists no ``pii``
       of its own (``pii: []`` says it keeps none).
   * - ``server``
     - The platform's settings — see :ref:`alerts`. Ducta keeps them in the file and
       does not read them.
   * - ``description``, ``metadata``
     - Documentation for people; the project's ``metadata`` is free-form.

.. _alerts:

The platform's settings: ``server``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Who hears about a run (``server.alerts``), what Ducta Sentinel may do on its own
(``server.sentinel``), what the AI features may do with the project (``server.ai``)
and which environments only some users may run (``server.protected_environments``)
are decided by the platform that runs Ducta, ducta-server, which validates and
documents them (ducta-server's ``docs/project_sections.md``). Ducta keeps the
``server`` block as written and never reads it: ``ducta start`` sends no alert, calls
no model and runs in whatever environment it is given.

.. code-block:: yaml

   server:
     protected_environments: [prod, staging]
     alerts:
       - when: [failure]
         channels: [{type: slack, webhook_env: SLACK_WEBHOOK_URL}]

Before 0.4.0 these were root keys (``alerts``, ``sentinel``, ``ai``) and
``governance.protected_environments``; written there, the project does not load and
the error says where each one moved.

Settings
~~~~~~~~

``settings`` accepts every engine setting except ``input_path``/``output_path``
(those are ``paths``). ``ducta config schema`` prints the complete, current list.

**Common** — what the projects ``ducta init project`` writes set, and most projects need:

.. list-table::
   :widths: 32 68
   :header-rows: 1

   * - Setting
     - Effect (default)
   * - ``mode``
     - ``local`` (default), ``databricks`` or ``distributed``.
   * - ``engine``
     - ``spark`` (default) or ``pandas``: what reads and writes the datasets. A
       dataset's own ``engine`` wins. See :ref:`pandas-engine`.
   * - ``max_parallel_nodes``
     - Independent nodes run in parallel, up to this many (4).
   * - ``evidence_level``
     - ``off``, ``record`` (default: a Run Certificate per run), ``required``
       (a run without its certificate fails) or ``signed`` (needs
       ``DUCTA_CERTIFICATE_KEY`` for HMAC or ``DUCTA_CERTIFICATE_PRIVATE_KEY`` for
       Ed25519). See :doc:`tutorials/certificates`.
       Each certificate is written under the environment's output. With
       ``DUCTA_STORAGE_PATH`` (a folder) or ``DUCTA_STORAGE_BACKEND=s3``
       (``DUCTA_STORAGE_BUCKET``, ``DUCTA_STORAGE_PREFIX``) set, a copy also goes
       to that store, which the web app reads back. ``DUCTA_STORAGE_BACKEND=local``
       without a path keeps it in ``~/.ducta/storage`` (``$DUCTA_HOME/storage``
       when ``DUCTA_HOME`` is set).
   * - ``spark_config``
     - Spark session settings, e.g. ``{spark.sql.shuffle.partitions: 8}`` (a local
       session starts at 2). A local session always runs with
       ``spark.sql.variable.substitute: false`` (Spark would otherwise replace
       ``${env:NAME}`` in SQL with the process's environment); this and the cluster
       sizing keys (``spark.driver.memory``, ``spark.executor.memory``,
       ``spark.executor.instances``, ``spark.master``…) are not taken from
       ``spark_config``.
   * - ``log_level``
     - ``DEBUG``, ``INFO`` (default), ``WARNING``, ``ERROR``.
   * - ``mlops`` / ``mlflow``
     - Experiment tracking and the model registry: ``mlops: {enabled, required, path,
       promotion_policy, gc}`` — see :doc:`mlops`. The flat ``mlops_enabled``,
       ``mlops_required`` and ``mlops_path`` are aliases.
   * - ``fail_on_error``
     - ``true`` (default): a dataset the node could not write fails the node.
       ``false``: the error is logged, the node carries on, and the certificate
       records an evidence gap for each output that was not written. In a stream,
       ``true`` also stops every query when one node fails for good (exit 4, certificate
       ``failed``); ``false`` keeps the other nodes running until Ctrl+C.

**Advanced** — leave them out until a project needs them; the defaults are meant to be right:

.. list-table::
   :widths: 32 68
   :header-rows: 1

   * - Setting
     - Effect (default)
   * - ``node_timeout_seconds`` / ``execution_timeout_seconds``
     - Time limit per node (1800) and per run (3600). A node over its limit is
       cancelled — its Spark jobs are interrupted and it can no longer write.
       Streaming pipelines are not bounded by the run limit.
   * - ``run_lock``
     - Exclusive lock on each output dataset while a run writes it:
       ``{enabled: true, backend: local|storage, on_conflict: fail|wait}``.
       Use ``storage`` when runs start on different hosts.
   * - ``fingerprint_mode``
     - How much of each dataset its fingerprint covers: ``auto`` (default —
       the Delta version, the run's window, or the whole dataset when it is
       small), ``exact``, ``exact_crypto``, ``sample`` or ``schema``.
   * - ``in_memory_handoff``
     - Pass a node's output to its dependants in memory instead of re-reading
       it (false). Only an output that replaces the whole dataset is passed on: after
       an append, a merge, ``partition_overwrite: dynamic`` or a ``replaceWhere`` the
       dataset is more than what the node wrote, so the next node reads it. A frame
       passed on still gets the dataset's ``partition_filter``, the run's window and a
       fingerprint, as a read would.
   * - ``quality``
     - Reusable check profiles and custom check modules — see
       :ref:`quality-config`.
   * - ``fill_none_on_error``
     - A dataset that fails to load aborts the node (``false``, default). With
       ``true`` the node receives ``None`` for it instead, and the certificate
       records an evidence gap.
   * - ``max_input_workers``
     - Datasets a node loads at the same time (the number of inputs, at most 4).
   * - ``preflight_enabled``
     - Validate the project before a run and stop on errors (``true``, default).
       ``false`` skips it; ``ducta config validate`` still works.
   * - ``delta_package``
     - Maven coordinate of the Delta Lake jar a **local** session loads, e.g.
       ``io.delta:delta-spark_2.12:3.2.1``. By default Ducta picks the build that
       matches the installed PySpark; set it only when yours has none. (Kafka is
       wired the same way when a stream node uses ``format: kafka``; a
       ``spark.jars.packages`` in ``spark_config`` is added to both; a connector
       given as a file in ``spark.jars`` is not downloaded.)
   * - ``ml_default_sanity_checks``
     - ML nodes whose inputs nothing checks (no ``input_checks``, no contract on
       what they read) get a minimal input check (``empty_dataset``) (``true``,
       default). ``false`` turns that off for the
       project; ``input_checks: {<input>: {enabled: false}}`` on a node turns it off there.
   * - ``default_model_version``
     - The ``model_version`` of an ML node that sets none (its own, nor its
       pipeline's).
   * - ``mlops_storage_path``
     - Where ``ducta experiment``, ``ducta model`` and the server look for
       tracking when the project has no ``mlops.path`` (tried before
       ``DUCTA_MLOPS_PATH``).
   * - ``format_policy``
     - Which formats streams may use: ``supported_inputs``, ``supported_outputs``,
       ``compatibility_map`` (which stream sources can read a batch output of
       each format, for hybrid pipelines) and ``checkpoint_required_inputs``.
       Each key you write replaces the built-in list.

The blocks among them take only the keys Ducta reads; any other is an error that
names them (``mlflow: {tracking_urii: …}`` — did you mean ``tracking_uri``?):

- ``mlflow``: ``enabled``, ``experiment_name``, ``tracking_uri``, ``registry_uri``,
  ``tags``, ``artifact_location``, ``enable_autolog``, ``nested_runs``, ``required``.
- ``run_lock``: ``enabled``, ``backend``, ``dir``, ``ttl_seconds``, ``on_conflict``,
  ``wait_timeout_seconds``.
- ``chain``: ``reuse_materialized``, ``staleness_check``, ``state_dir``, ``on_gate_blocked``.
- ``quality``: ``profiles``, ``gate``, ``extensions``, ``enabled``, ``output``,
  ``baseline_max_age_days``.
- ``mlops``: ``enabled``, ``required``, ``path``, ``promotion_policy``, ``gc``
  (``max_versions_per_model``, ``model_retention_days``), ``storage_path``.
- ``ingestion``: ``sources_path``; ``format_policy``: the four keys above.

``ml_info`` is set by Ducta for each run and cannot be written in ``settings``.

catalog.yaml
------------

Every dataset the project reads or writes, declared **once**. A node refers to
a dataset by its name; the catalog says where it is and how to handle it.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # catalog.toml
         [orders_raw]
         description = "Orders as exported by the shop"
         format = "csv"
         path = "${paths.input}/orders.csv"

         [orders_raw.options]
         header = true

         [orders_raw.incremental]
         column = "order_date"

         [orders_raw.quality]
         empty_dataset = true

         [orders_raw.quality.schema]
         expected_columns = [
             "order_id",
             "amount",
             "order_date",
         ]

         ["silver.sales.orders"]
         format = "delta"

         ["silver.sales.orders".write]
         mode = "merge"

         ["silver.sales.orders".write.merge]
         keys = [
             "order_id",
         ]

         ["gold.sales.daily"]
         format = "parquet"
         path = "${paths.output}/${env}/gold/daily"

         ["gold.sales.daily".write]
         mode = "overwrite"
         partition = [
             "order_date",
         ]

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # catalog.yaml
         orders_raw:
           description: Orders as exported by the shop
           format: csv
           path: ${paths.input}/orders.csv
           options: {header: true}
           incremental: {column: order_date}      # read + fingerprint only the run's window
           quality:                               # contract: checked wherever it is read
             empty_dataset: true
             schema: {expected_columns: [order_id, amount, order_date]}
         silver.sales.orders:                     # no path: <output>/<env>/silver/sales/orders
           format: delta
           write:
             mode: merge
             merge: {keys: [order_id]}
         gold.sales.daily:
           format: parquet
           path: ${paths.output}/${env}/gold/daily
           write: {mode: overwrite, partition: [order_date]}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "orders_raw": {
             "description": "Orders as exported by the shop",
             "format": "csv",
             "path": "${paths.input}/orders.csv",
             "options": {
               "header": true
             },
             "incremental": {
               "column": "order_date"
             },
             "quality": {
               "empty_dataset": true,
               "schema": {
                 "expected_columns": [
                   "order_id",
                   "amount",
                   "order_date"
                 ]
               }
             }
           },
           "silver.sales.orders": {
             "format": "delta",
             "write": {
               "mode": "merge",
               "merge": {
                 "keys": [
                   "order_id"
                 ]
               }
             }
           },
           "gold.sales.daily": {
             "format": "parquet",
             "path": "${paths.output}/${env}/gold/daily",
             "write": {
               "mode": "overwrite",
               "partition": [
                 "order_date"
               ]
             }
           }
         }

.. list-table::
   :widths: 20 80
   :header-rows: 1

   * - Key
     - Meaning
   * - ``format``
     - ``csv``, ``json``, ``parquet``, ``delta``, ``orc``, ``avro``, ``xml``,
       ``query`` (SQL/JDBC) or ``pickle``. Required. (Kafka and other streams
       are configured on ``kind: stream`` nodes.)
   * - ``path``
     - File, directory or URI. Optional for a three-part name — see below.
   * - ``table``
     - A metastore / Unity Catalog table instead of a path (with
       ``catalog_name``/``schema_name`` where needed).
   * - ``engine``
     - ``spark`` or ``pandas``: what reads and writes this dataset. Default:
       ``settings.engine`` — see :ref:`pandas-engine`.
   * - ``options``
     - Reader options, passed to Spark as-is (``header``, ``sep``,
       ``mergeSchema``…). A CSV reads with ``header``, ``quote`` and ``escape``
       set to ``"`` and ``multiLine: true``, so what Ducta writes reads back the
       same. ``multiLine`` keeps a file in one Spark partition: set
       ``multiLine: false`` on a large file with no line breaks inside values.
       An empty string in a CSV reads back as null.
   * - ``schema``
     - A DDL string (``"order_id BIGINT, amount DOUBLE"``) applied when reading.
   * - ``incremental``
     - ``{column: …}``: Ducta filters the read to ``--start-date``/``--end-date``
       on that column (pushed down to the source) and fingerprints only that
       window, so a daily run over a three-year table costs one day.
   * - ``read``
     - Delta time travel: ``{version: 12}`` or ``{timestamp: "2026-01-31"}``.
   * - ``write``
     - How a node writes it — see below.
   * - ``quality``
     - The dataset's contract: checks run on every read, by any node.
       Same shape as a node's ``quality`` block (:ref:`quality-config`).

.. _pandas-engine:

The pandas engine
~~~~~~~~~~~~~~~~~

``settings.engine: pandas`` (or ``engine: pandas`` on one dataset) reads and writes
with pandas: no JVM, and a project whose datasets are all pandas never starts Spark.
Nodes get pandas DataFrames; quality checks, gates and Run Certificates work the same.

.. code-block:: yaml

   settings:
     engine: pandas            # every dataset; a dataset's `engine: spark` overrides it

* Formats: ``csv``, ``json`` (JSON lines; ``options: {multiLine: true}`` for one
  document), ``parquet`` (``pip install "ducta[local]"``) and, to read, ``excel``
  (``pip install "ducta[excel]"``; ``options: {sheet: <name>}``; formulas are read as
  the values the file saved, never computed).
* CSV options as Spark spells them: ``header``, ``sep``/``delimiter``, ``encoding``,
  plus ``decimal``.
* Write modes: ``overwrite`` (default; the folder is replaced in one step),
  ``append``, ``ignore`` and ``error``. ``merge``, Delta, Unity Catalog, JDBC and
  streams need Spark.
  ``ducta check`` (and every run, before it reads anything) reports a pandas dataset
  that needs Spark — a Spark-only format, ``table:``, ``write.mode: merge``, a stream —
  and says to give it ``engine: spark``.
* A dataset is a folder of ``part-*`` files, as Spark writes it, so either engine reads
  what the other wrote.
* What a node returns does not choose the engine: a pandas DataFrame on a Spark dataset
  is converted to Spark, as always.

Another format, or another engine for one, is a class with ``read(source, config)`` or
``write(df, path, config)`` registered for the whole process:

.. code-block:: python

   from ducta import register_reader

   register_reader("feather", MyFeatherReader, engine="pandas")

**Ingesting from a database without Spark.** ``kind: ingest`` also runs on the pandas
engine, from PostgreSQL, MySQL or MariaDB, and SQL Server. Install the extra of your
database:

.. code-block:: bash

   pip install "ducta[ingest]"                    # PostgreSQL
   pip install "ducta[mysql]"                     # MySQL / MariaDB
   pip install "ducta[sqlserver]"                 # SQL Server

The session is read-only and statements time out. Other source types are read with
Spark only.

**Which hosts Ducta connects to.** A host that is, or resolves to, a cloud metadata
address is always refused, for JDBC sources too. ``DUCTA_PRIVATE_NETWORKS=deny`` also
refuses loopback and private addresses, for a shared machine. A program that runs
Ducta can keep its own secrets out of source credentials by listing their variable
names in ``DUCTA_RESERVED_ENV`` (comma separated).

Where a dataset lives
~~~~~~~~~~~~~~~~~~~~~

A dataset without ``path`` or ``table`` whose name has three parts —
``schema.sub_folder.table`` — lives at
``<paths.output>/<env>/<schema>/<sub_folder>/<table>``. That convention keeps
environments apart without writing a single path: ``silver.sales.orders`` is
``data/dev/silver/sales/orders`` under ``--env dev`` and
``data/prod/silver/sales/orders`` under ``--env prod``. Any other dataset needs a
``path`` (or ``table``, or ``query`` for a SQL source).

Writing
~~~~~~~

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # catalog.toml
         ["silver.sales.customers"]
         format = "delta"

         ["silver.sales.customers".write]
         mode = "merge"
         partition = [
             "country",
         ]

         ["silver.sales.customers".write.merge]
         keys = [
             "customer_id",
         ]
         when_matched = "update_all"
         when_not_matched = "insert_all"
         delete_when = "src._deleted = true"
         schema_evolution = false

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # catalog.yaml
         silver.sales.customers:
           format: delta
           write:
             mode: merge
             merge:
               keys: [customer_id]
               when_matched: update_all          # update_all | ignore | {update: [cols]}
               when_not_matched: insert_all      # insert_all | ignore
               delete_when: "src._deleted = true"
               schema_evolution: false
             partition: [country]

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "silver.sales.customers": {
             "format": "delta",
             "write": {
               "mode": "merge",
               "merge": {
                 "keys": [
                   "customer_id"
                 ],
                 "when_matched": "update_all",
                 "when_not_matched": "insert_all",
                 "delete_when": "src._deleted = true",
                 "schema_evolution": false
               },
               "partition": [
                 "country"
               ]
             }
           }
         }

``mode`` is ``overwrite`` (default), ``append``, ``ignore``, ``error`` or
``merge``. ``merge`` is an upsert on ``keys`` for Delta outputs; a batch with
duplicate keys fails with the offending keys rather than Delta's own error,
unless ``merge.dedupe_order_by: <column>`` keeps the row with the highest value of
that column per key (a stream writing the dataset needs it most: one micro-batch
often holds two changes of a row). A first run creates the table, with the rows
deduplicated the same way. For a Delta overwrite of one slice only, use
``overwrite_strategy: replaceWhere`` with ``partition_col`` or
``replace_predicate``; the run's ``--start-date``/``--end-date`` window is the
slice when the dataset names none. For a partitioned file output
(Parquet, CSV, JSON, ORC) ``partition_overwrite: dynamic`` replaces only the
partitions the run wrote instead of the whole dataset (the default is
``static``). ``write.options`` holds writer options when they differ from the
reader's ``options``. See :doc:`best_practices` for choosing between them.

Two settings guard what a dataset already holds:

- ``overwrite_schema`` (Delta, default ``false``): an overwrite whose columns differ
  from the table's — one missing, one added, or a type changed — fails and writes
  nothing. Set it to ``true`` when the new schema is intended: the overwrite then
  replaces the table's schema too.
- ``allow_empty`` (default ``false``): a node that produced 0 rows fails instead of
  overwriting a dataset that holds data with nothing. Set it to ``true`` when an
  empty result is a valid answer (for a slice written with ``replaceWhere``, a day
  with no rows). A dataset that holds nothing yet is written either way; an
  ``append`` (or a ``dynamic`` partition overwrite) of 0 rows writes nothing and
  keeps what is there.

When a node has several outputs, all of them are checked before any is written:
a format the session cannot write, or a path that cannot be created, fails the
node with none written. If a write still fails halfway, the certificate's
evidence gaps name the outputs that already hold this run's data.

.. _catalog-folder:

A catalog split by layer
~~~~~~~~~~~~~~~~~~~~~~~~

Past a few dozen datasets one ``catalog.yaml`` is hard to scan. Replace it with a
``catalog/`` folder: every file in it (any depth) is a mapping of dataset names to
datasets, and together they are the catalog.

.. code-block:: text

   catalog/
   ├── sources.yaml     # raw inputs and seeds (names with no layer prefix)
   ├── bronze.yaml
   ├── silver.yaml
   └── gold.yaml

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # catalog/silver.toml
         ["silver.sales.orders"]
         description = "Orders, deduplicated and typed"
         format = "delta"

         ["silver.sales.orders".write]
         mode = "merge"

         ["silver.sales.orders".write.merge]
         keys = [
             "order_id",
         ]

         ["silver.sales.orders".quality.null_rate]
         columns = [
             "order_id",
         ]
         threshold = 0.0

         ["silver.sales.orders".quality.duplicates]
         columns = [
             "order_id",
         ]
         max_duplicate_rate = 0.0

         ["silver.sales.orders".quality.gate]
         max_errors = 0

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # catalog/silver.yaml
         silver.sales.orders:
           description: Orders, deduplicated and typed
           format: delta
           write:
             mode: merge
             merge: {keys: [order_id]}
           quality:
             null_rate: {columns: [order_id], threshold: 0.0}
             duplicates: {columns: [order_id], max_duplicate_rate: 0.0}
             gate: {max_errors: 0}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "silver.sales.orders": {
             "description": "Orders, deduplicated and typed",
             "format": "delta",
             "write": {
               "mode": "merge",
               "merge": {
                 "keys": [
                   "order_id"
                 ]
               }
             },
             "quality": {
               "null_rate": {
                 "columns": [
                   "order_id"
                 ],
                 "threshold": 0.0
               },
               "duplicates": {
                 "columns": [
                   "order_id"
                 ],
                 "max_duplicate_rate": 0.0
               },
               "gate": {
                 "max_errors": 0
               }
             }
           }
         }

Two rules keep it unambiguous. A project keeps its datasets in **one place**:
``catalog.yaml`` next to a ``catalog/`` folder is an error. And a dataset is
declared **once**: the same name in two files is an error that names both files.
Errors and ``ducta config explain`` cite the real file and line
(``catalog/silver.yaml:4``). The files may be YAML, TOML or JSON, as everywhere.

When the API edits a dataset it writes it back to the file that declares it; a new
dataset goes to ``catalog/<layer>.yaml`` (``catalog/sources.yaml`` when its name has
no layer).

pipelines/<name>.yaml
---------------------

One file per pipeline; the file's name is the pipeline's name.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/etl.toml
         description = "Orders to daily totals"
         requires_dates = true

         [nodes.clean]
         run = "pipelines.etl:clean"
         outputs = [
             "silver.sales.orders",
         ]

         [nodes.clean.inputs]
         raw = "orders_raw"

         [nodes.clean.quality.checks.null_rate]
         columns = [
             "order_id",
         ]
         threshold = 0

         [nodes.clean.quality.checks.duplicates]
         columns = [
             "order_id",
         ]

         [nodes.clean.quality.gate]
         max_errors = 0
         on_fail = "skip_downstream"

         [nodes.daily]
         run = "pipelines.etl:daily"
         inputs = [
             "silver.sales.orders",
         ]
         outputs = [
             "gold.sales.daily",
         ]
         timeout_seconds = 600
         retry = 1

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/etl.yaml
         description: Orders to daily totals
         requires_dates: true
         nodes:
           clean:
             run: pipelines.etl:clean              # module:function
             inputs: {raw: orders_raw}             # parameter → dataset
             outputs: [silver.sales.orders]
             quality:
               checks:
                 null_rate: {columns: [order_id], threshold: 0}
                 duplicates: {columns: [order_id]}
               gate: {max_errors: 0, on_fail: skip_downstream}
           daily:
             run: pipelines.etl:daily
             inputs: [silver.sales.orders]         # depends on `clean`: inferred from the data
             outputs: [gold.sales.daily]
             timeout_seconds: 600
             retry: 1

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "description": "Orders to daily totals",
           "requires_dates": true,
           "nodes": {
             "clean": {
               "run": "pipelines.etl:clean",
               "inputs": {
                 "raw": "orders_raw"
               },
               "outputs": [
                 "silver.sales.orders"
               ],
               "quality": {
                 "checks": {
                   "null_rate": {
                     "columns": [
                       "order_id"
                     ],
                     "threshold": 0
                   },
                   "duplicates": {
                     "columns": [
                       "order_id"
                     ]
                   }
                 },
                 "gate": {
                   "max_errors": 0,
                   "on_fail": "skip_downstream"
                 }
               }
             },
             "daily": {
               "run": "pipelines.etl:daily",
               "inputs": [
                 "silver.sales.orders"
               ],
               "outputs": [
                 "gold.sales.daily"
               ],
               "timeout_seconds": 600,
               "retry": 1
             }
           }
         }

Pipeline keys
~~~~~~~~~~~~~

.. list-table::
   :widths: 26 74
   :header-rows: 1

   * - Key
     - Meaning
   * - ``nodes``
     - The pipeline's nodes, by name.
   * - ``type``
     - ``batch``, ``ml``, ``streaming`` or ``hybrid`` — selects the executor.
       Optional: Ducta deduces it from the nodes (only stream nodes:
       ``streaming``; stream and other nodes: ``hybrid``; a node with
       ``ml_stage`` or ``model``: ``ml``; otherwise ``batch``). A declared type
       must be able to run the nodes: ``type: batch`` with a stream node is an
       error on that line, and ``type: hybrid`` with no stream node a warning.
   * - ``requires_dates``
     - ``true`` (default): runs need ``--start-date``/``--end-date``. Set
       ``false`` for pipelines that always process everything.
   * - ``depends_on``
     - Pipelines to run before this one, as a chain. Rarely needed: a pipeline that
       reads a dataset another pipeline writes runs it first without it (see
       `What waits for what`_); declare one only for an order no dataset shows. With
       ``reuse_if_materialized: true`` an upstream whose outputs already exist
       for the same inputs is skipped. A chain checks every pipeline's
       ``requires_dates`` before the first one runs: without dates it stops at
       once and names the pipeline that needs them.
   * - ``spark_config``
     - Spark settings for this pipeline only.
   * - ``model_version``, ``split``, ``hyperparams``, ``hyperparams_config``
     - ML pipelines — see :doc:`mlops`. A node may set ``split``, ``hyperparams`` and
       ``model_version`` too, overriding the pipeline's; ``ml_stage: training`` or
       ``evaluation`` binds it to apply the pipeline's split.
   * - ``description``, ``metadata``
     - Documentation; ``metadata``'s recognised keys (``owner``, ``sla``…) are
       described above.

Node keys
~~~~~~~~~

.. list-table::
   :widths: 26 74
   :header-rows: 1

   * - Key
     - Meaning
   * - ``run``
     - ``package.module:function``, imported relative to the project root.
   * - ``inputs``
     - ``{parameter: dataset}`` — each dataset is passed to the function
       argument of that name (preferred), or ``[dataset, …]`` passed
       positionally.
   * - ``outputs``
     - Where the DataFrame the function returns is written. With several
       datasets, the same result is written to each (e.g. a Delta table and a
       CSV extract).
   * - ``after``
     - Nodes to run first when no dataset connects them (a node reading what another
       writes runs after it without it).
   * - ``quality``
     - Checks on the node's output and the gate that judges them.
   * - ``input_checks``
     - ``{dataset: {checks: …}}`` — checks on one input, for this node only.
   * - ``timeout_seconds``
     - This node's time limit (overrides ``node_timeout_seconds``).
   * - ``retry``
     - Retries after a failure (0–10, default 0).
   * - ``run_in_process``
     - Run the node in its own process, so a timeout can stop pure-Python
       code that never calls Spark.
   * - ``execution_mode``
     - ``vectorized``: the function receives its inputs as pandas DataFrames
       (collected with ``toPandas``) and a pandas result is converted back to
       Spark. Refused above ``execution_mode_max_rows`` rows per input (default
       5,000,000) so the driver does not run out of memory. The dataset key
       ``use_pandas`` does not do this — it applies only to pickle files.
   * - ``ml_stage``
     - ``feature_engineering``, ``training``, ``evaluation`` or ``serving``. A
       ``training``/``evaluation`` node must apply the pipeline's ``split``.
   * - ``split``, ``hyperparams``, ``model_version``
     - This node's own, overriding the pipeline's. A node with a ``split`` must apply
       it — see :doc:`mlops`.
   * - ``on_missing_input``
     - When an input does not exist yet: ``skip`` (default — the node and its
       dependants are skipped) or ``fail``.
   * - ``description``, ``metadata``
     - Documentation; ``metadata``'s recognised keys (``owner``, ``sla``…) are
       described above.

**Ordering comes from the data.** ``daily`` reads what ``clean`` writes, so it
runs after it; nodes with no path between them run in parallel. Node names are
unique across the project — certificates and the run ledger identify nodes by
name — and each node belongs to exactly one pipeline.

The function receives DataFrames and returns DataFrames; Ducta reads and
writes them:

.. code-block:: python

   # pipelines/etl.py
   from pyspark.sql import DataFrame, functions as F

   def clean(raw: DataFrame) -> DataFrame:
       return raw.dropDuplicates(["order_id"]).filter(F.col("amount") > 0)

   def daily(orders: DataFrame) -> DataFrame:
       return orders.groupBy("order_date").agg(F.sum("amount").alias("revenue"))

Node kinds
~~~~~~~~~~

``kind: transform`` is the default and runs your function. Two other kinds need
no code:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/landing.toml
         requires_dates = false

         [nodes.land_orders]
         kind = "ingest"
         outputs = [
             "bronze.shop.orders",
         ]

         [nodes.land_orders.ingest]
         source = "shop_db"
         table = "public.orders"
         columns = [
             "order_id",
             "amount",
             "order_date",
         ]
         where = "order_date >= '2026-01-01'"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/landing.yaml
         requires_dates: false
         nodes:
           land_orders:
             kind: ingest                          # copy from a database connection
             ingest:
               source: shop_db                     # a connection from `ducta init ingestion`
               table: public.orders
               columns: [order_id, amount, order_date]
               where: "order_date >= '2026-01-01'"
             outputs: [bronze.shop.orders]

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "requires_dates": false,
           "nodes": {
             "land_orders": {
               "kind": "ingest",
               "ingest": {
                 "source": "shop_db",
                 "table": "public.orders",
                 "columns": [
                   "order_id",
                   "amount",
                   "order_date"
                 ],
                 "where": "order_date >= '2026-01-01'"
               },
               "outputs": [
                 "bronze.shop.orders"
               ]
             }
           }
         }

An ``ingest`` node can read just the run's window with
``incremental: {column: order_date}``: Ducta adds
``order_date >= start AND order_date < end + 1 day`` to the statement sent to the
database (a ``query`` becomes the inner select). Without ``--start-date``/``--end-date``
the node reads everything.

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
         run = "pipelines.transforms:clean_events"

         [nodes.clean_events.stream.input]
         format = "file_stream"
         file_format = "json"
         schema = "event_id STRING, amount DOUBLE, ts TIMESTAMP"

         [nodes.clean_events.stream.input.options]
         path = "${paths.input}/events"

         [nodes.clean_events.stream.params]
         min_amount = 0.0

         [nodes.clean_events.stream.output]
         format = "parquet"
         path = "${paths.output}/${env}/silver/events"

         [nodes.clean_events.stream.streaming]
         checkpoint_location = "${paths.output}/${env}/_ckpt"
         output_mode = "append"
         trigger = "5s"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/events.yaml
         type: streaming
         requires_dates: false
         nodes:
           clean_events:
             kind: stream                          # Structured Streaming
             run: pipelines.transforms:clean_events  # fn(df) or fn(df, params)
             stream:
               input:
                 format: file_stream
                 file_format: json
                 options: {path: "${paths.input}/events"}
                 schema: event_id STRING, amount DOUBLE, ts TIMESTAMP
               params: {min_amount: 0.0}           # the function's params
               output:
                 format: parquet
                 path: ${paths.output}/${env}/silver/events
               streaming:
                 checkpoint_location: ${paths.output}/${env}/_ckpt
                 output_mode: append
                 trigger: 5s                       # or '5 minutes', available_now, once

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "type": "streaming",
           "requires_dates": false,
           "nodes": {
             "clean_events": {
               "kind": "stream",
               "run": "pipelines.transforms:clean_events",
               "stream": {
                 "input": {
                   "format": "file_stream",
                   "file_format": "json",
                   "options": {
                     "path": "${paths.input}/events"
                   },
                   "schema": "event_id STRING, amount DOUBLE, ts TIMESTAMP"
                 },
                 "params": {
                   "min_amount": 0.0
                 },
                 "output": {
                   "format": "parquet",
                   "path": "${paths.output}/${env}/silver/events"
                 },
                 "streaming": {
                   "checkpoint_location": "${paths.output}/${env}/_ckpt",
                   "output_mode": "append",
                   "trigger": "5s"
                 }
               }
             }
           }
         }

Each kind accepts only its own keys: an ``ingest`` node with ``run:`` is an
error. A stream node's ``run`` (or a registered ``stream.transform: {key, module,
params}``, not both) is applied to each micro-batch. A stream node is closed too: how it runs (``checkpoint_location``,
``trigger``, ``output_mode``, ``query_name``, ``watermark``) goes in its
``streaming:`` block, and the same key placed beside ``input`` or inside
``output`` is an error that says so — the engine never read it there.
``checkpoint_location`` and ``query_name`` have defaults; ``checkpoint_location``
is a base under which each node gets its own ``<pipeline>/<node>`` directory, so
the nodes of a project can share one. See :doc:`streaming` for stream nodes.

.. _connecting-nodes:

.. _declarative-steps:

Declarative steps
~~~~~~~~~~~~~~~~~

A ``transform`` node can list ``steps`` instead of naming a Python function in
``run``. Each step is one operation applied to the result of the one before; the first
applies to the node's first input. Ducta compiles them to one SQL statement and runs it
on Spark, or on DuckDB when the inputs are pandas frames (``pip install
"ducta[steps]"``). No user code runs.

.. code-block:: yaml

   # pipelines/daily_sales.yaml
   requires_dates: false
   nodes:
     daily_sales:
       inputs: {orders: sources.erp.orders, customers: sources.erp.customers}
       outputs: [gold.sales.daily]
       steps:
         - filter: "status = 'paid'"
         - derive: {net: "amount - tax"}
         - lookup: {with: customers, on: {customer_id: id}, columns: [region]}
         - aggregate: {by: [region, day], measures: {total: "sum(net)", orders: "count(*)"}}

``with`` and ``current`` name one of the node's inputs by its parameter name. A step that
names a column the data does not have stops the run with the step number and the columns
that exist.

.. list-table::
   :widths: 16 84
   :header-rows: 1

   * - Step
     - Example
   * - ``select``
     - ``select: [id, customer_id, amount]``
   * - ``drop``
     - ``drop: [tax, code]``
   * - ``rename``
     - ``rename: {amount: total}``
   * - ``cast``
     - ``cast: {id: text, amount: "decimal(10,2)", day: date}``
   * - ``filter``
     - ``filter: "status = 'paid'"``, or a list of conditions that must all hold
   * - ``derive``
     - ``derive: {net: "amount - tax"}``
   * - ``fill_nulls``
     - ``fill_nulls: {amount: 0}``
   * - ``join``
     - ``join: {with: customers, on: {customer_id: id}, how: inner, columns: [region]}``
       (``how``: ``inner``, ``left``, ``right``, ``full``)
   * - ``lookup``
     - ``lookup: {with: customers, on: {customer_id: id}, columns: {region: customer_region}}``
       (a left join that brings the listed columns)
   * - ``aggregate``
     - ``aggregate: {by: [customer_id], measures: {total: "sum(amount)", n: "count(*)"}}``
   * - ``deduplicate``
     - ``deduplicate: {keys: [id], order_by: ["amount desc"]}``
   * - ``union``
     - ``union: {with: [more]}``
   * - ``pivot``
     - ``pivot: {index: [customer_id], column: status, values: [paid, void], value: "sum(amount)"}``
   * - ``unpivot``
     - ``unpivot: {index: [id], columns: [status, code], name: field, value: content}``
   * - ``window``
     - ``window: {column: running, function: "sum(amount)", partition_by: [customer_id], order_by: [day]}``
   * - ``split``
     - ``split: {column: code, into: [letter, number], separator: "-"}``
   * - ``merge``
     - ``merge: {columns: [first, last], into: full_name, separator: " "}``
   * - ``scd2``
     - ``scd2: {current: history, keys: [customer_id], tracked: [tier], effective_date: "2026-01-01"}``
       (type-2 history: adds ``valid_from``, ``valid_to``, ``is_current``)

Expressions are a restricted subset of Spark SQL: a function outside it is refused.

.. _spark-variables:

**No** ``${...}`` **reaches Spark.** Spark replaces ``${env:NAME}``,
``${system:NAME}`` and ``${session.setting}`` in the SQL it parses, which would put
secrets of the process into the data. Ducta refuses a ``${...}`` that is still there
in ``steps``, a ``format: query`` dataset, a quality rule, ``reject_when``,
``partition_filter``, ``replaceWhere`` or ``delete_when``. Ducta's own ``${VAR}`` and
``${params.x}`` are not affected: they are resolved when the project loads. The query
of a ``kind: ingest`` node runs in the source database, so Spark never sees it.

Connecting nodes: one name per dataset
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Nodes connect through catalog names, never through paths: a node that reads
``bronze.shop.events`` runs after (or, for a stream, reads from) the node that
writes it. A stream node takes part by naming the dataset in its ``input`` or
``output`` instead of a source or sink, and the static side of a join in its
``lookups`` (see :doc:`streaming`, *Joins*):

.. code-block:: yaml

   # catalog.yaml
   raw.shop.events: {format: json, path: data/events, schema: "id INT, amount DOUBLE"}
   bronze.shop.events: {format: delta}
   gold.shop.daily: {format: parquet}

.. code-block:: yaml

   # pipelines/live.yaml — type is deduced: streaming
   requires_dates: false
   nodes:
     land_events:
       kind: stream
       stream:
         input: raw.shop.events          # a json file stream, with the dataset's schema
         output: bronze.shop.events      # where batch nodes reading it look for it

.. code-block:: yaml

   # pipelines/daily.yaml — reads what the stream has landed so far
   requires_dates: false
   nodes:
     daily:
       run: pipelines.shop:daily
       inputs: {events: bronze.shop.events}
       outputs: [gold.shop.daily]

The dataset gives the stream its format, path, options and partitioning: a
sink's options are the dataset's ``write.options`` (else its ``options``), and
``defaults.stream.output`` / ``defaults.stream.input`` apply only to inline
sources and sinks — a named one takes everything from the catalog. A
stream reads ``delta``, ``parquet``, ``json``, ``csv`` and ``kafka`` datasets
(file formats need a ``schema``; a ``kafka`` dataset with a ``schema`` has its
messages parsed as JSON of it, and ``on_malformed: quarantine | fail | keep`` on the
dataset says what happens to one that does not match — quarantine by default) and
writes the same formats with ``write.mode`` ``append`` (the default) or ``merge``
(Delta; ``write.merge.dedupe_order_by`` keeps the latest row of a key repeated in
a micro-batch). A batch pipeline
reading a stream's dataset does not wait for the stream; in a ``hybrid``
pipeline the batch nodes run before the streams, so one of them reading a
stream of the same pipeline is an error.

``ducta check`` points at connections that load but do nothing:

* a stream whose inline ``path`` is a catalog dataset's location — name the
  dataset instead, or nothing on the other side is connected to it;
* a dataset that no node writes and that has no path of its own, with the
  closest dataset that is written;
* a function parameter that no ``inputs`` key fills.

Each says what is at the other end of the connection::

   Wiring: pipelines/gold.yaml:6 node 'daily' reads 'bronze.shop.event'
     ← no node of the project writes it, and the catalog gives it no path of its own (it would be read from <paths.output>/<env>/bronze/shop/event)
     ← did you mean 'bronze.shop.events', which node 'land_events' writes?

A stream node writes through ``stream.output``: ``outputs:`` on a stream node is
an error.

What waits for what
^^^^^^^^^^^^^^^^^^^

Ducta deduces the order from the datasets, so ``after`` and ``depends_on`` are for
an order no dataset shows:

* **Nodes of one pipeline**: a node that reads a dataset another node of its pipeline
  writes runs after it. For a stream that means its named ``input`` and its
  ``lookups``: it starts once the node writing them has (a batch node of a ``hybrid``
  pipeline, or another stream).
* **Pipelines**: a pipeline that reads a dataset another pipeline writes waits for it,
  so ``ducta start --pipeline`` runs that pipeline first — a stream's ``lookups``
  included: the pipeline building its dimensions runs before it.
* **Except what a stream writes**: a stream never completes, so a pipeline reading what
  a stream of another pipeline writes does not run it first; it reads what has landed.
* **Paths connect nothing**: two streams sharing a path (one writes it, the other reads
  it, each by a ``path`` of its own) are not connected. Name the dataset in the catalog
  and write and read it by that name.

``ducta config graph`` prints every edge and why it is there, declared, deduced from
datasets, or both; with ``--pipeline`` also what ``ducta start`` runs, in order
(``--output-format json`` for tools):

.. code-block:: text

   orders.realtime_stream
     runs after  silver.dimensions  (deduced from silver.dimensions.customers, silver.dimensions.products)
     · bronze_ingest_orders_stream
     · silver_orders_enriched
         after bronze_ingest_orders_stream  (deduced from bronze.orders.stream)

   `ducta start --pipeline orders.realtime_stream` runs: bronze.dimensions → silver.dimensions → orders.realtime_stream

``ducta check`` says what the files need not say, and what they say that the data does
not back (``Dependencies:`` lines; ``source: graph`` in ``--output-format json``):

* an ``after`` or ``depends_on`` the data already implies — a note: it can go;
* a ``depends_on`` with no dataset behind it — a warning: keep it if the order is meant;
* a pipeline reading what a stream of another pipeline writes — a note: it is not run first;
* a stream reading the path another stream writes by a path of its own — a warning:
  name the dataset.

Pipelines that wait for each other in a loop, through ``depends_on`` or through the
datasets they read and write, are an error when the project loads.

.. _defaults-templates:

Say it once: defaults and pipeline templates
--------------------------------------------

A value shared by many datasets or nodes is written once.

**Defaults.** ``defaults`` in ``ducta.yaml`` (and, for nodes, in a pipeline file)
gives datasets and nodes the values they do not set themselves. Precedence, lowest
first: project ``defaults`` < pipeline ``defaults`` < the dataset or node itself <
the active environment's overrides.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # ducta.toml
         version = 2
         project = "sales"

         [paths]
         input = "data"
         output = "data"

         [defaults.catalog."bronze.*"]
         format = "parquet"

         [defaults.catalog."silver.*"]
         format = "parquet"

         [defaults.catalog."gold.*"]
         format = "csv"

         [defaults.node]
         retry = 2

         [defaults.stream.streaming]
         trigger = "10s"
         output_mode = "append"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: sales
         paths: {input: data, output: data}
         defaults:
           catalog:                           # {glob: dataset keys}, applied in order
             "bronze.*": {format: parquet}
             "silver.*": {format: parquet}
             "gold.*": {format: csv}
           node:                              # retry, timeout_seconds, on_missing_input, fail_fast
             retry: 2
           stream:                            # the `stream:` block of every stream node
             streaming: {trigger: 10s, output_mode: append}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "version": 2,
           "project": "sales",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "defaults": {
             "catalog": {
               "bronze.*": {
                 "format": "parquet"
               },
               "silver.*": {
                 "format": "parquet"
               },
               "gold.*": {
                 "format": "csv"
               }
             },
             "node": {
               "retry": 2
             },
             "stream": {
               "streaming": {
                 "trigger": "10s",
                 "output_mode": "append"
               }
             }
           }
         }

A ``quality`` default applies only to nodes that declare a ``quality`` block, so a
default gate does not turn every node into one with checks to run.
``ducta config explain`` shows which values came from defaults.

**Templates.** A pipeline file can build on a template: a pipeline written once,
with ``${params.name}`` placeholders, kept under ``templates/``. The template's
keys sit *under* the file's own — mappings merge, lists and scalars replace — and
a placeholder that is the whole value keeps its type. A placeholder also works
inside a **key**, which is how one template serves several pipelines: node names
are unique across the project, so each copy has to name its nodes differently.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/ml.risk.toml
         extends = "templates/ml_xgboost"
         description = "Early academic-risk warning"

         [params]
         target = "At_Risk"
         method = "stratified"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/ml.risk.yaml
         extends: templates/ml_xgboost
         params: {target: At_Risk, method: stratified}
         description: Early academic-risk warning   # replaces the template's description

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "extends": "templates/ml_xgboost",
           "params": {
             "target": "At_Risk",
             "method": "stratified"
           },
           "description": "Early academic-risk warning"
         }

.. code-block:: yaml

   # templates/ml_xgboost.yaml
   params:
     target: null                         # null: required. A value: its default.
     method: random
   type: ml
   requires_dates: false
   split: {method: "${params.method}", stratify_col: "${params.target}", seed: 42}
   nodes:
     train_${params.target}:              # a placeholder in a key names the node per copy
       description: "Train a model for ${params.target}"
       run: pipelines.ml:train
       ml_stage: training
       inputs: {features: silver.ml.features}
       outputs: [gold.ml.metrics]

Anything else the file writes is merged over the template: a
``nodes: {train_At_Risk: {retry: 3}}`` in ``ml.risk.yaml`` adds ``retry`` to the
template's ``train_At_Risk`` node and keeps the rest.
A template is not a pipeline: it is not discovered, it cannot extend another
template, and a parameter it does not declare is an error. There is no
conditional and no loop; if a template needs one, it is two templates. TOML has
no null, so a required parameter is written ``"<required>"`` there.

Two things to know about placeholders in keys. Only a plain value (text or a number)
can be part of a name — a list or a mapping is an error that says so — and two keys
that become the same name are an error, never a silent overwrite. And in YAML, write
such a template in block style: ``{raw: ${params.t}_raw}`` is not valid inside a
flow mapping (``{...}``) unless quoted, whereas ``raw: ${params.t}_raw`` on its own
line is fine.

.. _quality-config:

Quality checks and gates
------------------------

The same block — ``checks`` plus an optional ``gate`` — appears in three places:

- a dataset's ``quality`` in the catalog: a contract checked whenever any node
  reads it;
- a node's ``input_checks``: checks on one input for that node only — they
  replace the dataset's catalog contract for that node;
- a node's ``quality``: checks on what the node writes.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/etl.toml
         [nodes.clean]
         run = "pipelines.etl:clean"
         outputs = [
             "silver.sales.orders",
         ]

         [nodes.clean.inputs]
         raw = "orders_raw"

         [nodes.clean.input_checks.orders_raw.checks.row_count]
         min = 1

         [nodes.clean.quality]
         profile = "strict"

         [nodes.clean.quality.checks]
         empty_dataset = true
         duplicates = false

         [nodes.clean.quality.checks.null_rate]
         columns = [
             "order_id",
         ]
         threshold = 0

         [nodes.clean.quality.gate]
         max_errors = 0
         on_fail = "stop_all"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/etl.yaml
         nodes:
           clean:
             run: pipelines.etl:clean
             inputs: {raw: orders_raw}
             outputs: [silver.sales.orders]
             input_checks:
               orders_raw:
                 checks:
                   row_count: {min: 1}
             quality:
               profile: strict                     # checks from settings.quality.profiles
               checks:
                 null_rate: {columns: [order_id], threshold: 0}
                 empty_dataset: true               # `name: true` enables a check with its defaults
                 duplicates: false                 # `false` disables one the profile enables
               gate:
                 max_errors: 0
                 on_fail: stop_all                 # skip_downstream (default) | stop_all | warn_only

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "nodes": {
             "clean": {
               "run": "pipelines.etl:clean",
               "inputs": {
                 "raw": "orders_raw"
               },
               "outputs": [
                 "silver.sales.orders"
               ],
               "input_checks": {
                 "orders_raw": {
                   "checks": {
                     "row_count": {
                       "min": 1
                     }
                   }
                 }
               },
               "quality": {
                 "profile": "strict",
                 "checks": {
                   "null_rate": {
                     "columns": [
                       "order_id"
                     ],
                     "threshold": 0
                   },
                   "empty_dataset": true,
                   "duplicates": false
                 },
                 "gate": {
                   "max_errors": 0,
                   "on_fail": "stop_all"
                 }
               }
             }
           }
         }

Profiles live in ``ducta.yaml``:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # ducta.toml
         version = 2
         project = "sales"

         [paths]
         input = "data"
         output = "data"

         [settings.quality.profiles.strict.checks.empty_dataset]
         enabled = true

         [settings.quality.profiles.strict.checks.duplicates]
         columns = [
             "id",
         ]

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: sales
         paths: {input: data, output: data}
         settings:
           quality:
             profiles:
               strict:
                 checks:
                   empty_dataset: {enabled: true}
                   duplicates: {columns: [id]}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "version": 2,
           "project": "sales",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "settings": {
             "quality": {
               "profiles": {
                 "strict": {
                   "checks": {
                     "empty_dataset": {
                       "enabled": true
                     },
                     "duplicates": {
                       "columns": [
                         "id"
                       ]
                     }
                   }
                 }
               }
             }
           }
         }

Checks can also be listed directly, next to the gate, without the ``checks:``
level; any key that is not ``gate``, ``enabled``, ``fail_fast``, ``profile``,
``dataset_name`` or ``output`` is read as the name of a check:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/etl.toml
         [nodes.clean]
         run = "pipelines.etl:clean"
         outputs = [
             "silver.sales.orders",
         ]

         [nodes.clean.inputs]
         raw = "orders_raw"

         [nodes.clean.quality.null_rate]
         columns = [
             "order_id",
         ]
         threshold = 0

         [nodes.clean.quality.row_count]
         min = 400

         [nodes.clean.quality.gate]
         max_errors = 0

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/etl.yaml
         nodes:
           clean:
             run: pipelines.etl:clean
             inputs: {raw: orders_raw}
             outputs: [silver.sales.orders]
             quality:
               null_rate: {columns: [order_id], threshold: 0}
               row_count: {min: 400}
               gate: {max_errors: 0}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "nodes": {
             "clean": {
               "run": "pipelines.etl:clean",
               "inputs": {
                 "raw": "orders_raw"
               },
               "outputs": [
                 "silver.sales.orders"
               ],
               "quality": {
                 "null_rate": {
                   "columns": [
                     "order_id"
                   ],
                   "threshold": 0
                 },
                 "row_count": {
                   "min": 400
                 },
                 "gate": {
                   "max_errors": 0
                 }
               }
             }
           }
         }

**Parameters are checked when the project is loaded**, with the file and line:
an unknown parameter (``colums``), a value of the wrong type or outside its range
(``threshold: 5`` where a share between 0 and 1 is expected), and a near miss of a
built-in check's name (``null_rte``). The same table feeds the editor schema, so
``row_count: {min: ...}`` completes. A custom check declares its parameters with a
``CONFIG_SCHEMA`` on its class to get the same treatment; one that declares
nothing is accepted as before.

The checks available, their parameters and custom checks are in :doc:`quality`.

.. _profiles-file:

Profiles in their own file
~~~~~~~~~~~~~~~~~~~~~~~~~~

Quality profiles (named, reusable sets of checks) can live in
``quality/profiles.yaml`` instead of ``settings.quality.profiles``, which keeps
``ducta.yaml`` short:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # quality/profiles.toml
         [customers_dimension.checks.null_rate]
         columns = [
             "customer_id",
             "country",
         ]
         threshold = 0.0

         [customers_dimension.checks.duplicates]
         columns = [
             "customer_id",
         ]
         max_duplicate_rate = 0.0

         [strict.checks.empty_dataset]
         enabled = true

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # quality/profiles.yaml
         customers_dimension:
           checks:
             null_rate: {columns: [customer_id, country], threshold: 0.0}
             duplicates: {columns: [customer_id], max_duplicate_rate: 0.0}
         strict:
           checks:
             empty_dataset: {enabled: true}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "customers_dimension": {
             "checks": {
               "null_rate": {
                 "columns": [
                   "customer_id",
                   "country"
                 ],
                 "threshold": 0.0
               },
               "duplicates": {
                 "columns": [
                   "customer_id"
                 ],
                 "max_duplicate_rate": 0.0
               }
             }
           },
           "strict": {
             "checks": {
               "empty_dataset": {
                 "enabled": true
               }
             }
           }
         }

The file is merged into ``settings.quality.profiles`` before environments apply,
so an environment can still override one value
(``settings.quality.profiles.strict.checks...``). A profile defined in both places is
an error — there is no silent winner. Nodes and datasets use them exactly as before,
with ``profile: customers_dimension``.

.. _environments:

Environments
------------

Ducta knows five environments: ``base`` (the project as written; the default
when ``--env`` is omitted), ``dev``, ``sandbox`` (and ``sandbox_<developer>``),
``staging`` and ``prod``. ``--env`` also accepts ``production``,
``development``, ``test``/``testing``, and any other name you choose (``qa``).

``environments.<env>`` in ``ducta.yaml`` holds **only what differs**, and is
deep-merged over the whole project — settings, paths, catalog entries and
pipelines:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # ducta.toml
         version = 2
         project = "sales"

         [paths]
         input = "data"
         output = "data"

         [settings]
         max_parallel_nodes = 4

         [environments.dev.settings]
         max_parallel_nodes = 1
         log_level = "DEBUG"

         [environments.prod]
         "catalog.gold.sales.daily.write.mode" = "append"
         "pipelines.etl.nodes.clean.quality.gate.on_fail" = "stop_all"

         [environments.prod.paths]
         input = "s3://lake/raw"
         output = "s3://lake/curated"

         [environments.prod.settings]
         max_parallel_nodes = 16
         evidence_level = "signed"

         [environments.prod.settings.run_lock]
         backend = "storage"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: sales
         paths: {input: data, output: data}
         settings: {max_parallel_nodes: 4}
         environments:
           dev:
             settings: {max_parallel_nodes: 1, log_level: DEBUG}
           prod:
             paths: {input: s3://lake/raw, output: s3://lake/curated}
             settings: {max_parallel_nodes: 16, evidence_level: signed, run_lock: {backend: storage}}
             catalog.gold.sales.daily.write.mode: append
             pipelines.etl.nodes.clean.quality.gate.on_fail: stop_all

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "version": 2,
           "project": "sales",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "settings": {
             "max_parallel_nodes": 4
           },
           "environments": {
             "dev": {
               "settings": {
                 "max_parallel_nodes": 1,
                 "log_level": "DEBUG"
               }
             },
             "prod": {
               "paths": {
                 "input": "s3://lake/raw",
                 "output": "s3://lake/curated"
               },
               "settings": {
                 "max_parallel_nodes": 16,
                 "evidence_level": "signed",
                 "run_lock": {
                   "backend": "storage"
                 }
               },
               "catalog.gold.sales.daily.write.mode": "append",
               "pipelines.etl.nodes.clean.quality.gate.on_fail": "stop_all"
             }
           }
         }

- Mappings merge key by key; lists and scalars replace.
- A dotted key sets one value deep inside the project. Dataset names that
  contain dots resolve as you would expect (``catalog.gold.sales.daily.write.mode``).
- An override can only address ``settings``, ``paths``, ``catalog``,
  ``pipelines`` and ``metadata``, and the merged result is validated like the
  base project — an override cannot introduce an unknown key either.
- A dotted key must name something that exists. ``pipelines.etl.nodes.clena.retry``
  is an error at the line in ``ducta.yaml`` — *there is no node 'clena' in pipeline
  'etl' — did you mean 'clean'?* — and a typo in the last segment
  (``…nodes.clean.retyr``) is reported at ``ducta.yaml`` too, not at the pipeline
  file whose key it addressed. (A nested mapping can still add a whole new dataset or
  node to one environment.)
- ``sandbox_alice`` uses its own block if there is one, otherwise ``sandbox``'s.
  There is no other inheritance: ``staging`` does not pick up ``prod``'s block —
  repeat the keys, or share them with a YAML anchor.
- An environment without a block runs the base project, with a warning — unless its
  name looks like a typo of a declared one (``prdo`` for ``prod``): that is refused
  with "Did you mean 'prod'?" and exit code ``3``. ``base`` and ``sandbox_<you>``
  are never refused.

``ducta config validate --env prod`` validates one environment;
``ducta config validate`` validates the base project.

Variables and secrets
---------------------

Inside the catalog and settings:

- ``${paths.input}`` and ``${paths.output}`` — the environment's ``paths``;
- ``${env}`` — the active environment (``dev``, ``prod``…);
- ``${NAME}`` — the environment variable ``NAME`` of the process running Ducta,
  for values that differ per machine (``${DATA_ROOT}``, ``${WAREHOUSE_HOST}``).
  An unset variable is left as written. A name that holds a credential is refused,
  set or not: any part of it ``KEY``, ``SECRET``, ``TOKEN``, ``PASSWORD``,
  ``CREDENTIAL``…, or a value that carries a login inside it — ``URL``, ``URI``,
  ``DSN``, ``CONNECTION``, ``WEBHOOK``, ``PAT``, ``JWT``, ``AUTH``, ``SAS``
  (``${DATABASE_URL}`` is ``postgres://user:password@host``). A config value can be
  logged or written next to a run's certificate; give credentials to a connection
  instead (see below).

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # catalog.toml
         [events]
         format = "parquet"
         path = "${DATA_ROOT}/events/${env}"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # catalog.yaml
         events:
           format: parquet
           path: ${DATA_ROOT}/events/${env}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "events": {
             "format": "parquet",
             "path": "${DATA_ROOT}/events/${env}"
           }
         }

**Credentials never go in configuration.** ``${NAME}`` refuses variable names
that look like secrets — containing ``PASSWORD``, ``SECRET``, ``TOKEN``,
``KEY``, ``CREDENTIAL`` — because configuration values end up in logs and next
to Run Certificates. Instead:

- database connections for ``kind: ingest`` nodes read ``<SOURCE>_USER`` and
  ``<SOURCE>_PASSWORD`` together from the environment or together from a ``.env``
  file (``ducta init ingestion setup`` writes them) — one in each is an error, and a
  source cannot be named after the server's own secrets (``ducta_admin``,
  ``ducta_smtp``);
- cloud storage uses the platform's own credentials (instance profiles,
  Databricks secrets, ``AWS_*`` variables);
- the certificate signing key is ``DUCTA_CERTIFICATE_KEY``.

Keep ``.env`` out of version control.

File formats
------------

A project's files can be YAML, TOML or JSON: ``ducta.yaml``, ``ducta.toml`` or
``ducta.json``, and the same for ``catalog`` and each file under ``pipelines/``
(and ``templates/``). The format is only syntax; a project means the same thing
in all three, and files of different formats can live side by side — one pipeline
in YAML and another in TOML. A project keeps one file per role: ``ducta.yaml``
and ``ducta.toml`` together are an error, not a choice.

.. list-table::
   :widths: 14 43 43
   :header-rows: 1

   * - Format
     - Good for
     - Mind
   * - YAML
     - Pipelines: nested nodes and checks read best, and comments carry the
       explanations (the templates are YAML for this reason).
     - Words such as ``no`` or ``1e3`` are read as a boolean or a number; quote them.
   * - TOML
     - ``ducta.toml``: flat settings and environments that rarely change.
     - Deep trees turn into long ``[a.b.c.d]`` headers. No null: a ``null`` key is
       left out.
   * - JSON
     - Files written by tools, which round-trip exactly.
     - No comments. A top-level ``"$schema"`` key names the editor schema and is
       ignored.

Errors name the file and the line in every format. TOML locates every key written
as ``key = value`` under its table; a value inside an inline table or a
multi-line array is located at the line of the key that holds it.

The same project in the three formats
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The pipeline below is one file, ``pipelines/etl``, written three ways. Every tab
is the same pipeline: ``ducta config show --engine`` prints the same documents
for all of them, and each one passes ``ducta config validate`` and runs. The TOML
and JSON tabs are what ``ducta config convert`` writes from the YAML one.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml
         :caption: pipelines/etl.toml

         #:schema ../.ducta/schema/pipeline.json
         description = "Orders: land, clean, aggregate"
         type = "batch"
         requires_dates = false

         [nodes.extract]
         run = "pipelines.etl:extract"
         outputs = [
             "bronze.etl.raw_data",
         ]

         [nodes.extract.inputs]
         source_data = "source_data"

         [nodes.transform]
         run = "pipelines.etl:transform"
         outputs = [
             "silver.etl.clean_data",
         ]

         [nodes.transform.inputs]
         raw_data = "bronze.etl.raw_data"

         [nodes.transform.quality.null_rate]
         columns = [
             "amount",
         ]
         threshold = 0.0

         [nodes.transform.quality.range]
         column = "amount"
         min = 0

         [nodes.transform.quality.gate]
         max_errors = 0
         on_fail = "skip_downstream"

         [nodes.load]
         run = "pipelines.etl:load"
         outputs = [
             "gold.etl.final_output",
         ]

         [nodes.load.inputs]
         clean_data = "silver.etl.clean_data"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml
         :caption: pipelines/etl.yaml

         description: "Orders: land, clean, aggregate"
         type: batch
         requires_dates: false

         nodes:
           extract:
             run: pipelines.etl:extract
             inputs: {source_data: source_data}
             outputs: [bronze.etl.raw_data]

           transform:
             run: pipelines.etl:transform
             inputs: {raw_data: bronze.etl.raw_data}
             outputs: [silver.etl.clean_data]
             quality:
               null_rate: {columns: [amount], threshold: 0.0}
               range: {column: amount, min: 0}
               gate: {max_errors: 0, on_fail: skip_downstream}

           load:
             run: pipelines.etl:load
             inputs: {clean_data: silver.etl.clean_data}
             outputs: [gold.etl.final_output]

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json
         :caption: pipelines/etl.json

         {
           "$schema": "../.ducta/schema/pipeline.json",
           "description": "Orders: land, clean, aggregate",
           "type": "batch",
           "requires_dates": false,
           "nodes": {
             "extract": {
               "run": "pipelines.etl:extract",
               "inputs": {
                 "source_data": "source_data"
               },
               "outputs": [
                 "bronze.etl.raw_data"
               ]
             },
             "transform": {
               "run": "pipelines.etl:transform",
               "inputs": {
                 "raw_data": "bronze.etl.raw_data"
               },
               "outputs": [
                 "silver.etl.clean_data"
               ],
               "quality": {
                 "null_rate": {
                   "columns": [
                     "amount"
                   ],
                   "threshold": 0.0
                 },
                 "range": {
                   "column": "amount",
                   "min": 0
                 },
                 "gate": {
                   "max_errors": 0,
                   "on_fail": "skip_downstream"
                 }
               }
             },
             "load": {
               "run": "pipelines.etl:load",
               "inputs": {
                 "clean_data": "silver.etl.clean_data"
               },
               "outputs": [
                 "gold.etl.final_output"
               ]
             }
           }
         }


The project file follows the same rule:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml
         :caption: ducta.toml

         #:schema .ducta/schema/project.json
         version = 2
         project = "orders"

         [paths]
         input = "data"
         output = "data"

         [settings]
         mode = "local"
         max_parallel_nodes = 4

         [defaults.catalog."bronze.*"]
         format = "parquet"

         [defaults.catalog."silver.*"]
         format = "parquet"

         [defaults.catalog."gold.*"]
         format = "csv"

         [environments.dev.settings]
         max_parallel_nodes = 1
         log_level = "DEBUG"

         [environments.prod.settings]
         max_parallel_nodes = 8

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml
         :caption: ducta.yaml

         version: 2
         project: orders
         paths: {input: data, output: data}

         settings:
           mode: local
           max_parallel_nodes: 4

         defaults:
           catalog:
             "bronze.*": {format: parquet}
             "silver.*": {format: parquet}
             "gold.*": {format: csv}

         environments:
           dev:
             settings: {max_parallel_nodes: 1, log_level: DEBUG}
           prod:
             settings: {max_parallel_nodes: 8}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json
         :caption: ducta.json

         {
           "$schema": ".ducta/schema/project.json",
           "version": 2,
           "project": "orders",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "settings": {
             "mode": "local",
             "max_parallel_nodes": 4
           },
           "defaults": {
             "catalog": {
               "bronze.*": {
                 "format": "parquet"
               },
               "silver.*": {
                 "format": "parquet"
               },
               "gold.*": {
                 "format": "csv"
               }
             }
           },
           "environments": {
             "dev": {
               "settings": {
                 "max_parallel_nodes": 1,
                 "log_level": "DEBUG"
               }
             },
             "prod": {
               "settings": {
                 "max_parallel_nodes": 8
               }
             }
           }
         }


What changes from one to the next is only syntax:

* **Comments** exist in YAML and TOML (``#``), not in JSON. ``ducta init
  project --format toml|json`` and ``ducta config convert`` write no comments, so a
  project that is explained in its comments is best kept in YAML.
* **Editor schema.** YAML names it in a ``# yaml-language-server: $schema=``
  comment, TOML in a ``#:schema`` comment, JSON in a top-level ``"$schema"`` key.
  All three point at the files ``ducta config schema --out .`` writes under
  ``.ducta/schema/``.
* **Dotted names are quoted keys in TOML**: ``[defaults.catalog."bronze.*"]``,
  where YAML writes ``"bronze.*": {...}``.
* **Inline mappings** (``inputs: {raw_data: bronze.etl.raw_data}``) are a table
  in TOML (``[nodes.transform.inputs]``) and a nested object in JSON.

Pick the format per file, not per project: ``ducta.yaml`` can sit next to
``pipelines/etl.toml`` and ``pipelines/report.json``. To move a whole project
from one to another:

.. code-block:: bash

   ducta config convert --to toml --out ../orders-toml   # writes ducta.toml, catalog.toml, pipelines/*.toml
   cp -r pipelines/*.py ../orders-toml/pipelines/        # your Python and data are not copied
   cd ../orders-toml && ducta config validate

``ducta init project --format toml|json`` writes a new project in that format, and
``ducta config convert`` rewrites an existing project (see below). Converted
files carry no comments.

Checking a project
------------------

.. code-block:: bash

   ducta config validate                 # schema, references, cycles, input names — every problem at once
   ducta config validate --env prod      # the project as prod sees it
   ducta config list-pipelines           # what can run
   ducta start --pipeline etl --validate-only   # plus preflight: modules, functions, paths
   ducta config schema --out .           # refresh .ducta/schema/ for editor autocompletion

What it catches before anything runs, with the file and line: unknown keys and
near-miss names; references to datasets, nodes and pipelines that do not exist;
**dependency cycles** (through ``after``, through the data nodes read and write, and
between pipelines); a dotted environment override that names a node, pipeline or
dataset that is not there; and, in ``ducta config validate`` and ``ducta start
--validate-only``, an ``inputs`` key that is **not a parameter of the node's
function** — ``inputs: {raw_dat: …}`` for ``def clean(raw_data, …)`` — which would
otherwise fail only when the node runs, after the nodes before it had already
written their output.

It also warns, without failing, about what the run would trip on: a local source
file a node reads that no node writes and that is not there yet (the run would skip
that node and the ones after it), and a project that runs on Spark where PySpark is
not installed (``ducta start`` then stops before running anything).

To see what a project resolves to, and why:

.. code-block:: bash

   ducta config show --env prod                  # the project after templates, defaults, overrides
   ducta config show --pipeline etl --format toml  # one pipeline and its datasets, as TOML
   ducta config show --engine --format json      # the five documents the engine reads
   ducta config explain settings.max_parallel_nodes --env prod
   ducta config diff dev prod                    # every value that differs
   ducta config graph --pipeline etl             # what waits for what, and why
   ducta config convert --to toml --out ../proj-toml

``explain`` follows one value through the file, the template it extends,
``defaults`` and the environment, with the file and line of each step:

.. code-block:: text

   settings.max_parallel_nodes = 8
     file                         4   ducta.yaml:15
     environments.prod            8   ducta.yaml:32

The JSON Schemas under ``.ducta/schema/`` give editors completion and inline
errors. With the VS Code YAML extension:

.. code-block:: json

   {
     "yaml.schemas": {
       ".ducta/schema/project.json": "ducta.yaml",
       ".ducta/schema/catalog.json": "catalog.yaml",
       ".ducta/schema/pipeline.json": "pipelines/*.yaml"
     }
   }

Conventions
-----------

A project reads the same to everyone when the names follow one pattern.

.. list-table::
   :widths: 22 38 40
   :header-rows: 1

   * - What
     - Convention
     - Example
   * - Dataset
     - ``layer.domain.table``; layers ``seed``, ``bronze``, ``silver``, ``gold``,
       ``ml``. The name places it on disk when it has no ``path``.
     - ``silver.sales.orders``
   * - Pipeline
     - ``layer.domain`` — the file name is the pipeline name.
     - ``pipelines/silver.sales.yaml``
   * - Node
     - ``verb_object`` in snake_case; a layer prefix only where the name would
       be ambiguous across pipelines.
     - ``clean_orders``, ``train_churn``
   * - ``inputs`` keys
     - The parameter name of the function the node runs, so the contract reads
       without opening the code.
     - ``inputs: {orders_raw: bronze.sales.orders}``
   * - Environments
     - ``dev``, ``sandbox``, ``staging``, ``prod``; ``sandbox_<developer>`` for
       personal ones.
     - ``environments: {prod: …}``

**One format per project.** Files of different formats can live side by side, but a
team that mixes three syntaxes pays for it in every review. Use YAML throughout (it
keeps comments), or TOML for a small project whose settings are flat; keep JSON for
files tools write (``ducta config show --format json``, the editor schemas).
``ducta config convert`` moves a whole project from one to another.

A project grows into this layout:

.. code-block:: text

   my_project/
   ├── ducta.yaml                 # project, paths, settings, environments (aim for < 40 lines)
   ├── catalog/                   # or one catalog.yaml while it is short
   │   ├── sources.yaml
   │   ├── bronze.yaml
   │   ├── silver.yaml
   │   └── gold.yaml
   ├── quality/
   │   ├── profiles.yaml          # reusable quality profiles
   │   └── pipelines/             # optional: a pipeline's checks outside its file
   │       └── silver.sales.yaml  #   node → {quality, input_checks}
   ├── pipelines/
   │   ├── bronze.sales.yaml      # <layer>.<domain>.yaml
   │   ├── silver.sales.yaml
   │   └── ml.churn_train.yaml
   ├── templates/                 # pipelines written once, used with extends/params
   ├── hyperparams/               # model hyperparameters, apart from the code
   ├── src/my_project/            # the functions nodes run
   └── .ducta/                    # generated: schemas, runs (keep out of git)

``ducta init project`` writes this layout. Data engineers mostly edit
``pipelines/`` and ``catalog/``; data scientists edit the ML pipeline's ``split``,
``hyperparams`` and ``model_version`` without touching Python:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/ml.churn_train.toml
         description = "Churn model — features, training, evaluation"
         type = "ml"
         requires_dates = false
         model_version = "2026.10"

         [hyperparams]
         n_estimators = 200
         max_depth = 8

         [split]
         method = "stratified"
         stratify_col = "churned"
         test_size = 0.2
         val_size = 0.2
         seed = 42

         [nodes.build_features]
         run = "churn.features:build_features"
         ml_stage = "feature_engineering"
         outputs = [
             "ml.churn.features",
         ]

         [nodes.build_features.inputs]
         orders = "silver.sales.orders"

         [nodes.train_model]
         run = "churn.model:train_model"
         ml_stage = "training"
         outputs = [
             "ml.churn.metrics",
         ]
         after = [
             "build_features",
         ]

         [nodes.train_model.inputs]
         features = "ml.churn.features"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/ml.churn_train.yaml
         description: Churn model — features, training, evaluation
         type: ml
         requires_dates: false
         model_version: "2026.10"
         hyperparams: {n_estimators: 200, max_depth: 8}
         split: {method: stratified, stratify_col: churned, test_size: 0.2, val_size: 0.2, seed: 42}
         nodes:
           build_features:
             run: churn.features:build_features
             ml_stage: feature_engineering
             inputs: {orders: silver.sales.orders}
             outputs: [ml.churn.features]
           train_model:
             run: churn.model:train_model
             ml_stage: training
             inputs: {features: ml.churn.features}
             outputs: [ml.churn.metrics]
             after: [build_features]

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "description": "Churn model — features, training, evaluation",
           "type": "ml",
           "requires_dates": false,
           "model_version": "2026.10",
           "hyperparams": {
             "n_estimators": 200,
             "max_depth": 8
           },
           "split": {
             "method": "stratified",
             "stratify_col": "churned",
             "test_size": 0.2,
             "val_size": 0.2,
             "seed": 42
           },
           "nodes": {
             "build_features": {
               "run": "churn.features:build_features",
               "ml_stage": "feature_engineering",
               "inputs": {
                 "orders": "silver.sales.orders"
               },
               "outputs": [
                 "ml.churn.features"
               ]
             },
             "train_model": {
               "run": "churn.model:train_model",
               "ml_stage": "training",
               "inputs": {
                 "features": "ml.churn.features"
               },
               "outputs": [
                 "ml.churn.metrics"
               ],
               "after": [
                 "build_features"
               ]
             }
           }
         }

A pipeline repeated for several sources is written once as a template and each
copy states only its parameters (see *Say it once* above):

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/bronze.customers.toml
         extends = "templates/ingest_csv"

         [params]
         table = "customers"
         source = "data/raw/customers.csv"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/bronze.customers.yaml
         extends: templates/ingest_csv
         params: {table: customers, source: data/raw/customers.csv}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "extends": "templates/ingest_csv",
           "params": {
             "table": "customers",
             "source": "data/raw/customers.csv"
           }
         }

Good practice
-------------

- Name datasets ``layer.domain.table`` (``silver.sales.orders``): the name
  documents the dataset and gives it a location in every environment for free.
- Give functions named parameters and map them with ``inputs: {param: dataset}``
  — reordering inputs can then never swap two DataFrames.
- Put a contract (``quality``) on datasets other teams produce; it guards every
  node that reads them.
- Keep ``environments`` blocks short. If one grows as large as the base
  project, the environments are probably different projects.
- Run ``ducta config validate`` in CI, next to your tests.
