Data Quality
============

Ducta checks data at the two moments that matter: **before** a node runs, on
what it reads, and **after**, on what it returns — before that is written, so a
blocking gate keeps bad data out of the output. A failing check can stop the
run, skip what depends on it, or only warn — and every outcome is recorded in
the run's certificate.

- **19 built-in checks** — schema, nulls, duplicates, ranges, freshness,
  drift, cross-table integrity, SQL business rules, a model's predictions — plus
  your own.
- **Contracts** on datasets, checked wherever they are read.
- **Gates** that turn check results into a decision.
- The same checks run on **Spark** and **pandas**.

Where checks go
---------------

The same block — ``checks``, plus an optional ``gate`` — goes in three places:

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Place
     - Runs
   * - A dataset's ``quality`` in ``catalog.yaml``
     - Before every node that reads the dataset: its **contract**.
   * - A node's ``input_checks``
     - Before that node only, on one input. Replaces the dataset's contract for
       that node.
   * - A node's ``quality``
     - After the node's function, on what it returns — before it is written. A
       blocking gate means the output is never written.

**Recommended:** a contract on every dataset you do not produce (sources, other
teams' tables); ``quality`` with a ``gate`` on every output another pipeline reads;
``input_checks`` only when one node needs something stricter than the contract.
Reuse a set of checks with a profile instead of copying it, and move a pipeline's
checks to ``quality/pipelines/`` (below) when they outgrow its file — one place per node.

Input checks: before a node runs
--------------------------------

A contract belongs to the dataset, so it protects every consumer — the right
place for data another team or system produces:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # catalog.toml
         [orders_raw]
         format = "csv"
         path = "${paths.input}/orders.csv"

         [orders_raw.options]
         header = true

         [orders_raw.quality]
         fail_fast = true
         empty_dataset = true

         [orders_raw.quality.schema]
         expected_columns = [
             "order_id",
             "amount",
             "order_date",
         ]

         [orders_raw.quality.row_count]
         min = 1000

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # catalog.yaml
         orders_raw:
           format: csv
           path: ${paths.input}/orders.csv
           options: {header: true}
           quality:
             fail_fast: true               # stop checking at the first failure
             empty_dataset: true
             schema: {expected_columns: [order_id, amount, order_date]}
             row_count: {min: 1000}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "orders_raw": {
             "format": "csv",
             "path": "${paths.input}/orders.csv",
             "options": {
               "header": true
             },
             "quality": {
               "fail_fast": true,
               "empty_dataset": true,
               "schema": {
                 "expected_columns": [
                   "order_id",
                   "amount",
                   "order_date"
                 ]
               },
               "row_count": {
                 "min": 1000
               }
             }
           }
         }

When a contract fails, the node does not run. What happens to the rest of the
pipeline is the gate's decision (below). Without a gate, a failing error-severity
check fails the node like an exception in its code, and the run fails (exit 4).

Output checks: after a node runs
--------------------------------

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

         [nodes.clean.quality.checks.null_rate]
         columns = [
             "order_id",
         ]
         threshold = 0

         [nodes.clean.quality.checks.duplicates]
         columns = [
             "order_id",
         ]

         [nodes.clean.quality.checks.range]
         column = "amount"
         min = 0
         max = 1000000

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
             quality:
               checks:
                 null_rate: {columns: [order_id], threshold: 0}
                 duplicates: {columns: [order_id]}
                 range: {column: amount, min: 0, max: 1000000}
               gate:
                 max_errors: 0
                 on_fail: stop_all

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
                   },
                   "range": {
                     "column": "amount",
                     "min": 0,
                     "max": 1000000
                   }
                 },
                 "gate": {
                   "max_errors": 0,
                   "on_fail": "stop_all"
                 }
               }
             }
           }
         }

``check_name: true`` enables a check with its defaults; ``false`` disables it
(useful to switch off one check of a profile). The checks run on what the node
returns, which every one of its outputs receives; ``dataset_name`` only names the
quality reports (default: the node's name).

Checks in their own files
-------------------------

A node's ``quality`` and ``input_checks`` can live outside its pipeline file, when
they outgrow it or another person owns them. The blocks are the same — moving them
is a cut and paste:

.. code-block:: yaml

   # quality/pipelines/etl.yaml — the checks of pipeline etl, node by node
   transform:
     input_checks:
       raw: {null_rate: {columns: [amount], threshold: 0.0}}
     quality:
       profile: keyed
       range: {column: amount, min: 0}
       gate: {max_errors: 0, on_fail: skip_downstream}

.. code-block:: yaml

   # quality/pipelines/etl/load.yaml — or one file for one node
   quality:
     row_count: {min: 1}

- ``quality/pipelines/<pipeline>.<ext>`` maps node names to their blocks;
  ``quality/pipelines/<pipeline>/<node>.<ext>`` holds one node's blocks. YAML,
  TOML or JSON.
- A file naming a pipeline or a node that does not exist is an error with a
  suggestion, never a block that runs nowhere. So is a block written in two
  places (the pipeline file and a quality file, or both quality files).
- They count as the node's own: errors point at the quality file's line,
  ``environments`` overrides reach them
  (``pipelines.etl.nodes.transform.quality.gate.on_fail: stop_all``), and
  ``ducta config explain`` names the file. The web app writes a changed check
  back to the file it came from.
- Other files in ``quality/`` (``profiles.yaml``, check files for
  ``ducta quality run -c``) are not affected.

Checked before anything runs
----------------------------

``ducta check`` (and ``ducta config validate``) report, with file and line: an
unknown check (near a built-in name) or parameter, a parameter of the wrong type
or range (``threshold: 5``), a ``severity`` other than ``error``/``warning``, a
``profile`` defined nowhere (a profile defined only for an environment is
accepted), a gate's ``required_checks`` or ``score_weights`` naming a check the
block does not have (a required check that never runs blocks every run). When a
dataset's contract declares its columns (``schema.expected_columns``), a check
naming a column outside that list is a warning (``Quality:``) with the closest
name.

See what will be checked, where each block comes from, and the gate that judges it:

.. code-block:: bash

   ducta config show --quality --pipeline etl

.. code-block:: text

   etl:
     transform:
       inputs:
         raw (bronze.etl.raw): {from: input_checks (quality/pipelines/etl.yaml:3), checks: [null_rate], ...}
       output:
         from: quality/pipelines/etl.yaml:5
         profile: keyed
         checks: [duplicates (profile), range]
         gate: {max_errors: 0, on_fail: skip_downstream}
         runs_on: what the node returns
     load:
       inputs:
         clean (silver.etl.clean): not checked

Gates
-----

A gate turns the checks' results into a pass or a block:

.. list-table::
   :widths: 28 72
   :header-rows: 1

   * - Key
     - Effect
   * - ``max_errors``
     - Blocks when more error-severity checks fail. Default ``0``. (Without any
       gate, a failing error-severity check fails the node instead — no
       ``on_fail``, the run fails.)
   * - ``max_warnings``
     - Logs a warning when more warning-severity checks fail (never blocks).
   * - ``min_pass_rate``
     - Blocks when the share of passing checks is lower (``0.95`` = 95 %).
   * - ``required_checks``
     - Blocks when any of these checks fails — or is missing.
   * - ``score_threshold`` + ``score_weights``
     - Blocks when the weighted score (0–1) is lower, e.g.
       ``score_weights: {schema: 0.5, null_rate: 0.3, duplicates: 0.2}``.

When a gate blocks, ``on_fail`` decides what happens:

- ``skip_downstream`` *(default)* — the node's dependants are skipped;
  independent branches keep running and the run does not fail.
- ``stop_all`` — the whole run stops and fails.
- ``warn_only`` — the failure is logged and the pipeline continues.

Every node's gate outcome — score, pass/fail, errors and warnings — is recorded
in the Run Certificate's ``quality`` section, so the certificate proves which
gates a run passed.

Gates can be stricter in production only:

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

         [environments.prod]
         "pipelines.etl.nodes.clean.quality.gate.on_fail" = "stop_all"
         "pipelines.etl.nodes.clean.quality.gate.max_errors" = 0

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: sales
         paths: {input: data, output: data}
         environments:
           prod:
             pipelines.etl.nodes.clean.quality.gate.on_fail: stop_all
             pipelines.etl.nodes.clean.quality.gate.max_errors: 0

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
           "environments": {
             "prod": {
               "pipelines.etl.nodes.clean.quality.gate.on_fail": "stop_all",
               "pipelines.etl.nodes.clean.quality.gate.max_errors": 0
             }
           }
         }

Profiles
--------

A profile is a named set of checks, defined once in ``ducta.yaml`` (or in
``quality/profiles.yaml``, which keeps ``ducta.yaml`` short — see
:ref:`profiles-file`) and used by any block with ``profile:``. The block's own ``checks`` are merged on top, and
a profile name that does not exist is an error, not a silent no-op:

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

         [settings.quality.profiles.keyed.checks.empty_dataset]
         enabled = true

         [settings.quality.profiles.keyed.checks.duplicates]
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
               keyed:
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
                 "keyed": {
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

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/customers.toml
         [nodes.dedupe]
         run = "pipelines.customers:dedupe"
         outputs = [
             "silver.crm.customers",
         ]

         [nodes.dedupe.inputs]
         raw = "customers_raw"

         [nodes.dedupe.quality]
         profile = "keyed"

         [nodes.dedupe.quality.checks.null_rate]
         columns = [
             "email",
         ]
         threshold = 0.05

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/customers.yaml
         nodes:
           dedupe:
             run: pipelines.customers:dedupe
             inputs: {raw: customers_raw}
             outputs: [silver.crm.customers]
             quality:
               profile: keyed
               checks:
                 null_rate: {columns: [email], threshold: 0.05}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "nodes": {
             "dedupe": {
               "run": "pipelines.customers:dedupe",
               "inputs": {
                 "raw": "customers_raw"
               },
               "outputs": [
                 "silver.crm.customers"
               ],
               "quality": {
                 "profile": "keyed",
                 "checks": {
                   "null_rate": {
                     "columns": [
                       "email"
                     ],
                     "threshold": 0.05
                   }
                 }
               }
             }
           }
         }

Available checks
----------------

``ducta quality list`` prints every registered check, including yours.

.. list-table::
   :widths: 24 76
   :header-rows: 1

   * - Category
     - Checks
   * - Structural
     - ``schema`` (``expected_columns``, ``strict``), ``row_count`` (``min``,
       ``max``), ``null_rate`` (``columns``, ``threshold``), ``empty_dataset``,
       ``duplicates`` (``columns``, ``max_duplicate_rate``; several columns
       check the *combination*), ``range`` (``column``, ``min``, ``max``;
       numbers stored as text are compared as numbers, a column with values that
       are not numbers fails), ``accepted_values`` (``column``, ``values``,
       ``max_rate``, ``ignore_nulls``: every value is one of a fixed set; the
       failure quotes up to 5 others), ``referential_integrity`` (``column``,
       ``reference_dataset``, ``reference_column``, ``allow_null``: every value
       exists in the other dataset), ``schema_drift`` (``baseline_schema``
       ``{column: type}``, ``detect_missing_cols``, ``detect_new_cols``,
       ``allow_type_changes``). ``schema`` also takes ``expected_schema``
       (``{column: type}``).
   * - Temporal
     - ``freshness`` (``column``, ``max_age_hours`` or ``max_age_business_days``
       with ``holidays`` and ``weekends_included``; a latest value more than an
       hour in the future fails: it is wrong data, not fresh data),
       ``incremental_volume`` (against the median of the last ``window`` runs that
       passed, default 30: fails below ``min_threshold_ratio`` of it, once
       ``min_historical_samples`` runs exist), ``anomaly_detection``
       (whether a column's ``mean`` — or ``null_rate``, with ``metrics`` — left
       what recent runs did; see :ref:`anomaly detection <anomaly-detection>`)
   * - Distribution
     - ``drift_detection`` (each column against the dataset's stored baseline:
       a number column by PSI over the baseline's deciles, ``psi_threshold``
       0.2; any other by its category shares, ``jensen_shannon_threshold`` 0.1;
       a column it could not compare says why; ``columns``, ``min_categories``
       default 2, ``topk_categories``, ``use_scipy``), ``statistical``
       (``test_type: shapiro | ks | chi_square``, ``columns``, ``alpha``,
       ``min_samples``, ``max_rows``)
   * - Cross-table
     - ``cross_table_referential`` (``column``, ``reference_dataset``,
       ``reference_column``, ``allow_null``), ``dataset_completeness``
       (``column``, ``reference_dataset``, ``reference_column``,
       ``direction``: ``a->b``, the default, wants every value of this dataset in
       the reference, ``b->a`` the reverse, ``bidirectional`` both; above
       ``distinct_limit`` distinct values on a side it warns that it cannot compare)
   * - Business
     - ``business_rules`` — ``rules``, SQL predicates each row must satisfy, with
       ``max_failures_allowed`` violating rows tolerated
       (``rule_type: python`` runs lambdas on the driver: the dataset is collected
       once, and the check fails without running them above ``max_rows``,
       default 5,000,000)
   * - Model output
     - ``prediction_contract`` (``column``, ``min``, ``max``, ``allow_null``),
       ``prediction_rate`` (``column``, ``threshold``, ``min``, ``max``: the share
       of rows flagged), ``prediction_drift`` (``column``, ``reference``,
       ``reference_column`` — default ``column`` —, ``method: psi | ks``, ``threshold``)

Output checks that compare with another dataset name it — ``reference_dataset`` for
``referential_integrity``/``dataset_completeness``, ``reference`` for
``prediction_drift``. It must be in the catalog (``ducta config validate`` says
so, with a suggestion, when it is not); the run reads it like an input, reusing it
when the node already read it, and the certificate records its fingerprint.

Checking a model's predictions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A serving node's output is a prediction column. Data checks ask whether data is
well formed; these ask whether the model is behaving:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         [score]
         ml_stage = "serving"
         inputs = [
             "new_customers",
         ]
         outputs = [
             "gold.churn.scores",
         ]

         [score.model]
         name = "churn"
         stage = "production"
         method = "predict_proba"
         output_col = "churn_score"

         [score.quality.prediction_contract]
         column = "churn_score"
         min = 0
         max = 1

         [score.quality.prediction_rate]
         column = "churn_score"
         threshold = 0.5
         min = 0.05
         max = 0.6

         [score.quality.prediction_drift]
         column = "churn_score"
         reference = "gold.churn.validation_scores"

         [score.quality.gate]
         max_errors = 0

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         score:
           ml_stage: serving
           model: {name: churn, stage: production, method: predict_proba, output_col: churn_score}
           inputs: [new_customers]
           outputs: [gold.churn.scores]
           quality:
             prediction_contract: {column: churn_score, min: 0, max: 1}
             # A model that suddenly flags everyone, or no one, has a broken input.
             prediction_rate: {column: churn_score, threshold: 0.5, min: 0.05, max: 0.6}
             # Scores distributed as on the set the model was validated on.
             prediction_drift: {column: churn_score, reference: gold.churn.validation_scores}
             gate: {max_errors: 0}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "score": {
             "ml_stage": "serving",
             "model": {
               "name": "churn",
               "stage": "production",
               "method": "predict_proba",
               "output_col": "churn_score"
             },
             "inputs": [
               "new_customers"
             ],
             "outputs": [
               "gold.churn.scores"
             ],
             "quality": {
               "prediction_contract": {
                 "column": "churn_score",
                 "min": 0,
                 "max": 1
               },
               "prediction_rate": {
                 "column": "churn_score",
                 "threshold": 0.5,
                 "min": 0.05,
                 "max": 0.6
               },
               "prediction_drift": {
                 "column": "churn_score",
                 "reference": "gold.churn.validation_scores"
               },
               "gate": {
                 "max_errors": 0
               }
             }
           }
         }

``prediction_drift`` compares the statistic itself with ``threshold`` (PSI 0.2
or KS 0.1 by default), not a p-value: on large data every difference is
"significant". It is a warning by default; ``severity: error`` makes it block.

.. _anomaly-detection:

``anomaly_detection`` compares a run with the recent runs. Each run's history
entry keeps the mean and null rate of the columns it watches; a run is compared
with the last ``window`` (30) of them by a robust z-score — its distance from
their median in units of their spread (1.4826 × the median absolute deviation),
never below 1 % of the median — and fails above ``z_score_threshold`` (3). It
measures how unusual *this load* is: a mean 62 % up or half a column set to 0
fails. It is a property of the whole dataset, not a flag on rows; scoring rows
is a model's job (:doc:`mlops`).

Until ``min_history`` (5) runs are recorded, the mean is compared by relative
change instead — with those runs' median, or the baseline's mean on the second
run — and fails above ``max_relative_change`` (0.3). The series holds the runs that
passed and those that failed *only* on this check: a level that changes for good
fails its first runs, then becomes the norm once it fills half the window (lower
``window`` to accept a change sooner); a one-off spike does not move the median.
Runs that failed for any other reason stay out.

On Spark the checks of one block read the data as few times as they can: a frame
that is not cached already is held in memory for them and released after, and
the row count, null counts and min/max/mean of every column the built-in checks
name are measured in one job. A pipeline's node output is cached by the run
itself; the checks never release it.

A check that names a column the dataset does not have **fails**; it does not
silently check nothing. ``ducta quality validate-config --node NAME`` checks a
node's checks and profiles without reading data, and
``ducta profile --input FILE`` proposes the checks a dataset already satisfies.

.. _profiling-a-dataset:

Profiling a dataset
-------------------

``ducta.profile_dataset(df, dataset_name=..., sample_rows=...)`` describes a
pandas, Spark or polars frame and returns a ``DatasetProfile``;
``profile.to_dict()`` is plain JSON:

- per dataset: ``row_count`` (always the full count), ``column_count``,
  ``duplicate_rows``, ``sampled``/``sample_rows``, and ``gaps`` (what could not
  be measured, and why);
- per column: type, nulls, distinct values (``None`` past the scan cap),
  ``is_key_candidate`` (unique and complete), the 10 most frequent values;
  numbers: min, max, p01, p99, mean, standard deviation and a 10-bin
  ``histogram``; dates: ``min_text``/``max_text``; text: ``min_length``,
  ``max_length``, ``mean_length`` and ``looks_like`` (``number`` or ``date``
  when 95 % of the values have that shape);
- ``anomalies``, findings rather than verdicts: ``constant``, ``mostly_null``
  (95 % or more missing), ``outliers`` (beyond 3 × the interquartile range),
  ``numbers_as_text``, ``dates_as_text``.

With ``sample_rows``, only ``row_count`` is exact. On Spark the histogram,
lengths, duplicates and anomalies are measured on a pandas sample of at most
100 000 rows.

The spec ``ducta profile`` proposes (``infer_spec``) is meant to pass the next
normal load, not only the one it read: no ``range`` on a key column (an id grows
with every load), bounds with a margin of the observed width on each side
(``strict`` none, ``balanced`` 10 %, ``lax`` 25 %; never below 0 for a column with
no negative value), one ``duplicates`` per key column (one over all of them would
check only the combination), and ``accepted_values`` for a text column of at most
20 categories when every one was seen at least 5 times on average.

Custom checks
-------------

.. code-block:: python

   # pipelines/quality_checks.py
   from ducta.check import BaseQualityCheck, register_check


   @register_check("positive_amounts")
   class PositiveAmounts(BaseQualityCheck):
       def __init__(self):
           super().__init__("positive_amounts")

       def _run_impl(self, df, config, adapter, context_datasets=None):
           # The adapter runs the same SQL condition on Spark and pandas.
           negatives = adapter.filter_where("amount < 0")
           return self._create_result(
               passed=negatives == 0,
               message=f"{negatives} row(s) with a negative amount",
               details={"negative_rows": negatives},
           )

Register the module in ``ducta.yaml`` and use the check like a built-in one:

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

         [settings.quality]
         extensions = [
             "pipelines.quality_checks",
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
             extensions: [pipelines.quality_checks]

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
               "extensions": [
                 "pipelines.quality_checks"
               ]
             }
           }
         }

An exception inside ``_run_impl`` becomes a failed result, not a crashed run.
The API server does not import extension modules (it never runs code from a
workspace's configuration); the CLI does.

Reports
-------

Each run writes its reports next to the environment's data:

.. code-block:: text

   <paths.output>/<env>/quality/
     <pipeline>/
       <node>/
         reports/<run_id>.json        # every check's result
         gate_results/<run_id>.json   # the gate's decision
         history.json                 # per run: rows, score, failed checks, column metrics
         baseline.json                # statistics drift_detection compares against

Reports are scoped per pipeline, so two pipelines with a node of the same name
never mix. ``settings.quality.output.base_path`` moves them elsewhere. A dataset
name with a ``/`` (``raw/orders``) gets its own folder, ``raw__orders``.

The baseline is saved from the first run that **passes** (no ERROR failure and,
with a gate, the gate passed): a load that fails never becomes the reference
later loads are compared with. It is dated, and a run that passes once it is
older than ``settings.quality.baseline_max_age_days`` (default 30; ``0`` keeps the
first one for good) renews it, so the reference follows the data. A number
column keeps its mean, standard deviation and decile cuts, any other column its
100 most frequent values; on Spark it is built with aggregations, without
collecting rows. A baseline saved by an earlier version is renewed by the next
run that passes. A baseline or history that
cannot be read on a run is reported in the report's ``persistence_warnings`` and
is not overwritten on that run.

``settings.quality.output`` can also keep every report as a dataset, for a dashboard
or an audit: ``enabled: true`` writes one row per check, for the sanity and
data-quality reports, at ``<quality>/_export/{sanity,dq}/<pipeline>/<node>/<run_id>``
as ``format`` (``parquet`` by default, ``delta``, ``json`` or ``csv``) with
``write_mode`` and ``partition_by``. ``global_summary: true`` adds one summary per
run, at ``<quality>/global_summary/<pipeline>/<run_id>.json``. ``<quality>`` is
``<paths.output>/<env>/quality`` (or ``output.base_path``) and ``<run_id>`` is the
run's own id, the one its reports and certificate carry.

``ducta quality run`` on a bare file is not part of a pipeline run: it writes to
``<workspace>/.quality/_adhoc/`` (``--workspace``, default the current directory). Read them with ``ducta quality report``, ``trend`` and ``score``, or
in the web app.
