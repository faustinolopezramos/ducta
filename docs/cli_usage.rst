CLI Command Reference
=====================

Every command runs against a **project**: the nearest directory, from the
current one upwards, holding a ``ducta.yaml`` (see :doc:`configuration`). Pass
``--base-path PATH`` to work on a project elsewhere. ``ducta <command> --help``
lists every option of a command.

.. code-block:: bash

   ducta init project --name sales                                  # create a project
   cd sales
   ducta check --env dev                                            # check it
   ducta start --env dev --pipeline etl \
     --start-date 2026-01-01 --end-date 2026-01-31                  # run it
   ducta certify list                                               # what ran, with evidence

``ducta`` on its own shows the project you are in, its pipelines and the commands
to run next (outside a project: how to create one). ``ducta --help`` lists the
commands by what they are for, the four you use every day first: ``list`` (the
project's pipelines), ``check`` (validate without running), ``start`` and
``stream``. ``ducta list`` and ``ducta check`` are shortcuts for
``ducta config list-pipelines`` and ``ducta config validate`` and take the same
options. ``ducta --version`` prints ``ducta X.Y.Z``.
``-e`` and ``-p`` are short for ``--env`` and ``--pipeline`` in every command.

What the terminal shows
-----------------------

A run logs every step as it happens: each node, its quality checks, the schema
of what it wrote, and an execution summary. Bookkeeping (folders created, the
``[node_status]`` lines ducta-server reads, the tracker's own run IDs) goes only to
the log file. ``-v`` / ``--verbose`` (before or after the command) adds debug
lines; ``-q`` / ``--quiet`` keeps only errors.
Everything is always in ``<project>/logs/ducta.log``, at debug level. Colour only
on a terminal; ``FORCE_COLOR=1`` keeps it in a pipe. Spark's own console lines come
from its JVM: on a local run Ducta hides the few warnings every run prints (loopback
hostname, native Hadoop, its own per-node scheduler pools, a stream stopped between
two micro-batches and the like) and keeps
the rest; ``-v`` shows them again. ``DUCTA_SPARK_QUIET=1`` silences them all (the
compact view below does that), ``0`` keeps every one; errors still reach you.

``DUCTA_CONSOLE=compact`` is an optional short view — a header, one line per node
(rows written, time, checks), a summary, and for a failure one block with the
line of your code that raised it and what to type next; it also writes the full
error to ``logs/last-error.txt``:

.. code-block:: text

   $ DUCTA_CONSOLE=compact ducta start -e dev -p etl
   ducta 0.2.0 · etl · dev · sales

     ✓ extract     508 rows → bronze.etl.raw_data     0.7s   2 checks passed
     ✓ transform   478 rows → silver.etl.clean_data   1.0s   4 checks passed
     ✓ load          5 rows → gold.etl.final_output   0.4s   2 checks passed

   ✓ etl finished in 4.5s · 3/3 nodes
     certificate  data/dev/.ducta/runs/1a58…/certificate.json
     inspect      ducta certify show --run-id 1a586806

``ducta start`` — run a pipeline
--------------------------------

.. code-block:: bash

   ducta start --pipeline NAME [--env ENV] [OPTIONS]

.. list-table::
   :widths: 34 66
   :header-rows: 1

   * - Option
     - Meaning
   * - ``--pipeline, -p NAME``
     - The pipeline to run (its file name under ``pipelines/``). Required.
   * - ``--env, -e ENV``
     - Environment: ``base`` (default), ``dev``, ``sandbox``,
       ``sandbox_<developer>``, ``staging``, ``prod`` or a name of your own.
   * - ``--start-date`` / ``--end-date``
     - The window to process (``YYYY-MM-DD``). Required by pipelines with
       ``requires_dates: true``; incremental datasets read only this window.
   * - ``--node, -n NAME``
     - Run one node only. The other nodes and the pipelines it depends on are
       not run: it reads their outputs as they are.
   * - ``--validate-only``
     - Validate the configuration and run preflight (modules import, functions
       exist, paths resolve) without running anything.
   * - ``--sanity-only``
     - Run the input checks of every node without running the nodes.
   * - ``--dry-run``
     - Log what would run, without running it: the chain of pipelines, in
       order, and which ones would be reused.
   * - ``--only``
     - Run this pipeline only: the pipelines it depends on are not run, their
       outputs are read as they are.
   * - ``--reuse-upstream``
     - In a chain, skip upstream pipelines whose outputs are
       still valid: same dates, configuration, code and input data as when they
       were written. Otherwise the upstream re-runs and the log says what
       changed.
   * - ``--rerun-all``
     - Re-run the whole chain, ignoring reuse settings. ``--only``,
       ``--reuse-upstream`` and ``--rerun-all`` exclude each other.
   * - ``--mode, -m {async,sync}``
     - Streaming and hybrid pipelines. Either way the command runs while the
       queries do — they live in its process. ``async`` (default) reports their
       status and stops them on Ctrl+C; ``sync`` waits inside the engine.
   * - ``--base-path PATH``
     - The project directory, when not running from inside it.
   * - ``--log-level LEVEL``, ``-v/--verbose``, ``-q/--quiet``, ``--log-file PATH``
     - How much the terminal shows (see above) and where the log goes.

ML pipelines add ``--model-version`` and ``--hyperparams JSON`` (shown in
``ducta start --help`` under *ML tuning*), and hyperparameter search. See
:doc:`mlops` for the experiments they produce.

.. list-table:: ML tuning options of ``ducta start``
   :widths: 30 70
   :header-rows: 1

   * - Option
     - Meaning
   * - ``--sweep FILE``
     - A YAML or JSON grid. List values are expanded into their cartesian
       product and one run is executed per combination, all tagged with a
       common ``sweep_id`` in the experiment tracker.
   * - ``--search``
     - Drives a real search strategy from the pipeline's ``hyperparams_config``
       (``algorithm: grid|random|bayesian``, honouring ``n_trials`` and
       ``objective.metric``) instead of the flat cartesian product ``--sweep``
       expands. Each trial's objective value is fed back to the strategy, so
       Bayesian search learns between trials. Each trial is a run of the whole
       pipeline with the trial's values as ``--hyperparams``; a training node that
       uses ``train_with_search`` fits exactly those values (see :doc:`mlops`), and
       a node that reads ``ml_context.hyperparams`` does the same. The objective
       metric must be one the run logs (``train_with_search`` logs it, as does a
       ``persist_model(metrics=...)`` call); a search file's ``hyperparams_config``
       is a key in the file at ``hyperparams_config_path``, which
       ``ducta config validate`` checks.
   * - ``--search-metric NAME``
     - The objective metric to optimize, overriding
       ``hyperparams_config.objective.metric``. Point it at a validation
       metric: selecting on a test metric invalidates it.
   * - ``--search-trials N``
     - The trial budget of ``--search`` (random and Bayesian), overriding
       ``n_trials``.
   * - ``--no-sweep-reuse``
     - Recompute everything on each sweep or search trial. By default the pipelines
       a trial's pipeline depends on (``depends_on``) are materialized once and
       reused, since trials differ only in hyperparameters; inside the trial's own
       pipeline, trials 2 and later run only the ``ml_stage: training`` nodes and
       the nodes after them, reading what the nodes before them wrote in trial 1.
   * - ``--sweep-parallel N``
     - Run N trials concurrently, each in its own process and its own output
       directory. Mutually exclusive with upstream reuse (an isolated trial has
       nothing shared to reuse), and not applied to Bayesian search, which needs
       each trial's result before choosing the next. Use it when training
       dominates the runtime, and leave ``--no-sweep-reuse`` off (the default)
       when feature engineering does.
   * - ``--max-sweep-size N``
     - Cap on the number of combinations a ``--sweep`` or ``--search`` grid may
       expand to (default: 50). Mirrors the API's ``max_sweep_size`` setting.

.. code-block:: bash

   # One month of the daily pipeline, in production
   ducta start --env prod --pipeline daily_sales --start-date 2026-01-01 --end-date 2026-01-31

   # Just one node, with debug logging
   ducta start -e dev -p etl -n clean -v

   # Everything that can be checked without running
   ducta start --env prod --pipeline etl --validate-only

Re-running one pipeline or node
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``ducta start -p X`` runs X and, first, every pipeline it depends on (see
``ducta config graph -p X``). When those already ran and only X, or one of its
nodes, has to run again — it failed, or its code changed, or a model needs
retraining — there is no need to run them again:

.. code-block:: bash

   # See what would run, and what would be reused
   ducta start -e dev -p ml.churn --dry-run

   # The pipelines before it reused when still valid, re-run when not
   ducta start -e dev -p ml.churn --reuse-upstream

   # This pipeline only: the pipelines before it are not run
   ducta start -e dev -p ml.churn --only

   # One node only, e.g. retrain the model on the features already written
   ducta start -e dev -p ml.churn -n train

``--only`` and ``--node`` read the upstream outputs as they are. When one does
not exist yet, the node is skipped (exit code 5) and the log names the pipeline
and node that write it, so you know what to run first.

Exit codes
~~~~~~~~~~

Orchestrators can act on the exit code of ``ducta start``:

.. list-table::
   :widths: 10 90
   :header-rows: 1

   * - Code
     - Meaning
   * - 0
     - Success.
   * - 1
     - Unexpected error.
   * - 2
     - The project cannot run as configured: no project found, invalid
       configuration, or a failed preflight.
   * - 3
     - Invalid command-line arguments — an unknown pipeline or node name, a
       malformed date, an ``--env`` that looks like a typo of a declared one.
   * - 4
     - The pipeline ran and failed: a node raised, or a quality gate blocked one.
       With ``--sweep`` or ``--search``: at least one trial failed.
   * - 5
     - The pipeline did not complete: nodes were skipped because a dataset they
       read is missing (an upstream that has not run). An optional extra that is
       not installed exits ``1`` and names the ``pip install`` to run; a package
       your code imports that is not installed fails preflight (``2``).
   * - 6
     - A security check refused a path or module.
   * - 7
     - **Locked**: another run is writing one of this pipeline's outputs.
       Nothing ran; retry later (see ``settings.run_lock``).
   * - 130
     - Interrupted by Ctrl+C. The run certificate says ``failed`` and lists the
       nodes that were cut off. Stopping a **stream** with Ctrl+C is how it ends:
       it exits ``0`` (``4`` if one of its nodes had failed).
   * - 143
     - Ended by ``SIGTERM`` (``docker stop``, systemd, Kubernetes). A batch run is
       never recorded as a success. A stream stopped this way is certified
       ``success`` (its journal says ``stopped``), unless one of its nodes had
       failed: then the certificate says ``failed`` and the exit code is ``4``.

``ducta init project`` — create a project
-----------------------------------------

.. code-block:: bash

   ducta init project --name sales                          # batch ETL, ./sales
   ducta init project --name churn --type ml --format toml --path ~/work/churn

Writes a project in the recommended layout: ``ducta.<ext>``, ``catalog/<layer>.<ext>``,
``quality/profiles.<ext>``, ``pipelines/``, the Python the nodes run, and the editor
schemas in ``.ducta/schema/``. ``--type`` is ``batch`` (default), ``ml``,
``ml-scoring``, ``streaming`` or ``hybrid`` (see below); ``--format`` is ``yaml`` (default, keeps the comments),
``toml`` or ``json``; ``--layout single`` keeps every dataset in one ``catalog.<ext>``.
The directory must be new or empty.

.. list-table:: What each ``--type`` writes
   :widths: 20 80
   :header-rows: 1

   * - ``--type``
     - What you get
   * - ``batch``
     - A batch pipeline across bronze/silver/gold with quality gates, sample
       data and code. Runs as generated.
   * - ``streaming``
     - Structured Streaming from a file source through registered transforms; the
       tables the nodes hand to each other are catalog datasets, so the order is
       deduced and each node checkpoints in its own folder.
   * - ``ml``
     - A churn model: Spark features, scikit-learn training, the split and
       hyperparameters declared in the pipeline file, a seeded run, and a
       baseline gate before the model is registered. Needs ``ducta[spark,mlops]``.
   * - ``ml-scoring``
     - Train and promote a model, then score new data with it: a ``serving`` node
       with no code, prediction checks against the validation scores, and the
       model version in the run certificate. Run ``train``, then ``score``. Needs
       ``ducta[spark,mlops]``.
   * - ``hybrid``
     - One ``type: hybrid`` pipeline: a batch node builds a dimension table, then
       a streaming query enriches orders against it (stream-static join). Runs
       to completion with ``ducta start -e dev -p orders``.

Every project starts with ``settings.evidence_level: record`` and an owner
(``metadata.owner: data-team``) on its pipelines and outputs: change them in the
files. A developer's own environment is a ``sandbox_<name>`` entry under
``environments:`` in ``ducta.yaml``.

``ducta config`` — inspect and check a project
----------------------------------------------

.. code-block:: bash

   ducta check [--env ENV] [--pipeline NAME] [--output-format rich|json]   # = config validate
   ducta list [--env ENV] [--filter TEXT] [--output-format table|json|list] # = config list-pipelines
   ducta config validate [--env ENV] [--pipeline NAME] [--output-format rich|json]
   ducta config list-pipelines [--env ENV] [--filter TEXT] [--output-format table|json|list]
   ducta config pipeline-info --pipeline NAME [--env ENV]
   ducta config schema [--out DIR]
   ducta config show [--env ENV] [--pipeline NAME] [--format yaml|toml|json] [--engine | --ml | --quality]
   ducta config explain PATH [--env ENV]
   ducta config diff ENV_A ENV_B
   ducta config graph [--pipeline NAME] [--env ENV] [--output-format rich|json]
   ducta config convert --to yaml|toml|json --out DIR

- ``validate`` checks the schema and every reference between files, then
  imports each node's function and checks its signature — without starting
  Spark. Every problem is reported with its file and line. It also prints warnings
  that never fail it: ``Wiring:`` (a dataset no node writes, a stream writing a catalog
  dataset by path, ``type: hybrid`` with no stream), ``Quality:`` (a check naming a
  column the dataset's contract does not declare) and ``Dependencies:`` (an ``after`` or
  ``depends_on`` the data already implies or does not back, a pipeline reading what a
  stream writes, two streams sharing a path). A streaming or hybrid pipeline also gets
  what ``ducta stream plan`` checks (a ``run`` or transform that cannot be found, a
  ``file_stream`` without a schema, a sink that refuses the output mode), so ``check``
  fails where ``stream run`` would. ``--output-format json`` prints one
  JSON document instead (every problem with file, line, node and fix; the warnings
  under ``wiring``) for CI and AI assistants; the exit code is the same.
- ``graph`` prints what waits for what: the pipelines each one runs first and the nodes
  each node runs after, each edge with why (declared, deduced from datasets, or a stream's
  that is not waited for). ``--pipeline`` limits it to one pipeline and adds what
  ``ducta start`` runs, in order; ``--output-format json`` gives the same as data.
- ``schema`` prints the JSON Schema of ``ducta.yaml``, ``catalog.yaml``, pipeline
  files, the search file (``hyperparams.yaml``) and the quality files
  (``quality/pipelines/``); ``--out .`` refreshes ``.ducta/schema/`` for editor
  completion.
- ``show`` prints the project as it resolves for an environment — templates,
  defaults and overrides applied — in any of the three formats; ``--engine``
  prints the five documents the engine reads; ``--ml`` prints what each ML node will
  be given (its split and where it was declared, whether it must apply it, its merged
  hyperparameters and model version, and what a ``--search`` would run — see
  :doc:`mlops`); ``--quality`` prints what each node checks (per input the block that
  applies, per output its checks and gate, each with its file — see :doc:`quality`).
- ``explain`` says where one value comes from (file, template, defaults or
  environment), with the file and line of each step.
- ``diff`` lists every value that differs between two environments.
- ``convert`` rewrites the configuration files in another format, in a new
  directory; comments are not carried over.

``ducta stream`` — streaming pipelines
--------------------------------------

.. code-block:: bash

   ducta stream plan --pipeline events [--env ENV] [--output-format table|json]
   ducta stream run --pipeline events [--env ENV] [--mode async|sync]
                    [--model-version V] [--hyperparams JSON]
   ducta stream status [--pipeline events] [--env ENV] [--execution-id ID] [--limit N]
                       [--output-format table|json]
   ducta stream reset --pipeline events [--node NODE]... [--env ENV] [--dry-run] [--yes]

``plan`` says what the stream would do without starting Spark: per node, what it
reads, what it writes, how often it fires and the checkpoint it will use, and
what would stop it (a transform that is not registered, a source path that does
not exist, a ``file_stream`` without a schema, an invalid node), plus warnings (a
merge without ``dedupe_order_by``, a stateful node without ``shuffle_partitions``).
It exits non-zero when there are errors.

``reset`` starts stream nodes from scratch: it removes each node's checkpoint, and the
``_spark_metadata`` batch log of a parquet/json/csv sink, after showing them and asking
(``--yes`` skips the question; without a terminal it is required). Use it after
changing a stateful node's logic or to reprocess a source. Data, quarantine and the
stream journal are kept; a running pipeline is refused (exit 3); cloud paths are
listed for you to delete.

``plan`` and ``run`` take a ``streaming`` or ``hybrid`` pipeline; a batch or ML one is
refused before anything runs (exit 2): run it with ``ducta start``.

``run`` keeps running while the queries do — they live in its process — and
stops them on Ctrl+C; a terminating trigger (``available_now``) ends it on its
own. It prints one header and a line per node (source → sink, trigger) and then, once a
node has reported, every 30 seconds and whenever a node changes state, a small table
with each node's state, rows per second and batch; a quiet source is shown as ``idle``,
a hung query as ``stalled``. When it ends it prints how long it ran and what each node
processed. ``DUCTA_STREAM_REPORT_SECONDS`` sets the interval; the checkpoints are in
``ducta stream plan``. A node that fails for good stops the whole stream and exits 4
while ``settings.fail_on_error`` is true (the default).

``status`` reads the stream journal, without Spark: the latest ``--limit`` runs (5) of
each streaming or hybrid pipeline (``--pipeline`` for one), whether each is running
(with its pid), stopped, failed or interrupted, and each node's batches and rows,
whichever terminal or process started it; ``--execution-id`` takes a prefix of the
execution or run id. A stream is stopped where it runs: Ctrl+C (or SIGTERM) in its
terminal, or through the server (``POST /api/executions/{id}/cancel``). There is no
``stop`` subcommand any more: it only ever saw streams of its own process.

Run from inside the project, or point ``--base-path`` (or ``--config``) at it.
A node's ``run: module:function`` is imported when the stream starts.
``--transforms-module MODULE`` imports modules that register transforms named by
``stream.transform`` (``settings.streaming_transform_modules`` does the same from
configuration). See :doc:`streaming`.

``ducta certify`` — Run Certificates
------------------------------------

Every run writes a self-hashed certificate — configuration fingerprint, input
and output fingerprints, quality outcomes — to
``<paths.output>/<env>/.ducta/runs/<run_id>/certificate.json``.

.. code-block:: bash

   ducta certify list [--env ENV]
   ducta certify show --run-id ID [--json]           # a unique prefix of the id is enough
   ducta certify verify --run-id ID                  # tamper check (and signature, if signed)
   ducta certify verify --run-id ID --require-signature  # CI: only an authenticated one passes
   ducta certify verify --run-id ID --reproduce      # re-run (over the run's dates, into
                                                     # .ducta/reproduce/) and compare outputs
   ducta certify diff RUN_A RUN_B                    # what changed between two runs

Each takes ``--env`` to find the environment's runs, or ``--dir`` for a runs
directory of your own. ``show`` gives an ML node's stage (``training``, ``serving``)
as its type, and a Models table: the model each node scored with (name, version,
stage when resolved, artifact hash) and the versions a training node registered.

See :doc:`tutorials/certificates`.

``ducta quality`` and ``ducta profile`` — data quality
------------------------------------------------------

.. code-block:: bash

   ducta quality list                                # every registered check
   ducta quality validate-config --node clean --env prod
   ducta quality run --input data.parquet --config checks.yaml [--fail-fast]
   ducta quality report --dataset silver.sales.orders --env dev [--pipeline P] [--all | --run-id ID]
   ducta quality trend --dataset silver.sales.orders --env dev [--last 20]
   ducta quality score --run-id ID --env dev
   ducta profile --input data.parquet [--strictness strict|balanced|lax] [--output checks.yaml]
                 [--sample-rows N] [--dataset-name NAME] [--format parquet|csv|json]

- ``validate-config`` checks a node's checks and profiles as an environment
  configures them, without reading data.
- ``run`` applies a checks file to a data file, outside any project.
- ``run`` and ``profile`` read the file in the format its extension says (``.csv``,
  ``.json``, ``.parquet``/``.pq``; anything else, such as a directory, as parquet);
  ``--format`` overrides it.
- ``profile`` reads a dataset and proposes the checks it already satisfies, with
  room for the next normal load (no range on a key, a margin on bounds) — a
  starting point for a contract. ``--sample-rows`` measures the columns on a sample
  (the row count stays exact); ``--fail-fast`` makes ``run`` stop at the first
  failing check.
- ``report --env`` reads what pipeline runs stored: ``--dataset`` is the dataset a
  node writes (``silver.sales.orders``) or the node that checked it, looked up in
  every pipeline (``--pipeline`` narrows it). Reading creates no folder.

See :doc:`quality`.

``ducta experiment`` and ``ducta model`` — MLOps
------------------------------------------------

.. code-block:: bash

   ducta experiment list --env dev [--pipeline NAME] [--limit 20]
   ducta experiment runs churn_model --env dev [--status completed] [--limit 10] [--sweep ID]
   ducta experiment show <run_id> --env dev
   ducta experiment compare <run_id> <run_id> [<run_id> ...] --env dev [--all]
   ducta experiment compare --last 3 [--experiment churn_model] --env dev
   ducta model list --env dev [--pipeline NAME]
   ducta model show churn_model --env dev [--version 3]
   ducta model promote churn_model 3 production --env prod
   ducta model gc --env prod --dry-run

``experiment list`` shows the experiments, ``runs`` the runs of one of them (newest
first, by the experiment's name — an ML pipeline's is the pipeline's name — or id), with
their validation and test metrics as columns; ``--sweep ID`` keeps only one search's
trials. ``show`` shows one run's parameters, final metrics, tags and artifacts, and
``compare`` several runs side by side — their parameters (``param_*``) and final
metrics (``metric_*``): the runs named, or with ``--last N`` the newest N (of
``--experiment``, else of every experiment). ``show`` and ``compare`` accept a unique
prefix of a run id, and all three take ``--output-format json`` for scripts.

The commands read the tracking directory of the pipeline. Pass ``--pipeline
schema.name`` (the name of the pipeline that ran) or ``--storage-path`` when the
project does not set ``settings.mlops.path``; without them the default directory is
``./mlops_data``, which is rarely where a pipeline wrote. A run id that does not
exist is a validation error (exit code 3) and names the directory it searched.

``model list`` shows every registered model, its versions, their stages, each one's
validation score and, for a search's trial, ``trial <search id>``; and
``model show NAME [--version N]`` one version: stage, metrics, hyperparameters, input
schema, library versions, the tracked run and the artifact's hash. ``experiment compare``
leaves out the parameters Ducta records itself (``_code_hash``,
``_environment_snapshot``, the fingerprints …); ``--all`` shows them. A ``--sweep``
ends naming its best run when it has a metric to rank by (``--search-metric`` or the
pipeline's ``hyperparams_config`` objective); a ``--search`` also names the
registered version that won and the ``ducta model promote`` command for it.

Promotion to ``production`` goes through the promotion policy
(``settings.mlops.promotion_policy`` of ``--env``, or of the base project without
it); ``--force`` bypasses it and the bypass is audit-logged. A project whose policy
cannot be read refuses the promotion (exit code 2) rather than skip the check.
``model gc`` keeps what ``settings.mlops.gc`` says (``max_versions_per_model``,
``model_retention_days``), as the web app does, plus the version in Production and
any version a pipeline pins (``model: {version: N}``); if the project cannot be read
it deletes nothing. See :doc:`mlops`.

``ducta init ingestion`` — database connections
-----------------------------------------------

.. code-block:: bash

   ducta init ingestion setup              # interactive: writes the connection and its .env credentials
   ducta init ingestion list
   ducta init ingestion test --source shop_db
   ducta init ingestion info --source shop_db

``test`` exits ``0`` when the connection answered, ``4`` when it failed, and ``5``
when it could not be tried: testing needs a Spark session, which the CLI does not
start, so from the terminal a connection is usually checked by the first pipeline
run that uses it. ``setup`` asks before saving a connection that failed.

``kind: ingest`` nodes read from these connections — see :doc:`configuration`.

The AI features and the web app: ducta-server
---------------------------------------------

Drafting with a model, the agents (Architect, Sentinel), the web app and its API are
a separate package that uses Ducta as its engine. Before 0.4.0 they were the
``ai``, ``ui`` and ``server`` commands of ``ducta``:

.. code-block:: bash

   pip install ducta-server
   ducta-server setup --provider ollama     # drafting with a model
   ducta-server ui                          # the web app and its API

``ducta skill`` — the skill for AI assistants
---------------------------------------------

.. code-block:: bash

   ducta skill install [--target agents|claude|codex|gemini|copilot] [--global] [--agents-md] [--force]
   ducta skill install --path DIR
   ducta skill export --zip ducta-skill.zip
   ducta skill path

Puts Ducta's agent skill where an AI coding assistant finds it (default: the
project's ``.agents/skills/`` and ``.claude/skills/``). See :doc:`ai_assistants`.

Next steps
----------

- :doc:`configuration` — every file and key
- :doc:`tutorials/batch_etl` — a pipeline from scratch
- :doc:`best_practices` — running Ducta in production
