MLOps & Experiment Tracking
============================

Ducta's MLOps module provides a unified infrastructure for managing the machine learning lifecycle. It focuses on observability, reproducibility, and deployment of models within your data pipelines.

Core Capabilities
-----------------

*   **Experiment Tracking**: Automatic logging of parameters, metrics, and models.
*   **Model Registry**: Centralized management of model versions and lifecycle stages (Staging, Production, Archived).
*   **Artifact Management**: Store models, plots, and datasets securely in cloud storage.
*   **MLflow Integration**: Native support for MLflow as a backend for tracking and registry.

Configuration
-------------

Ducta turns tracking on automatically for ``ml``-type pipelines — you don't call
any setup function in your code. One block, ``settings.mlops`` in ``ducta.yaml``,
steers it:

.. list-table::
   :widths: 30 15 55
   :header-rows: 1

   * - Key
     - Default
     - Description
   * - ``enabled``
     - auto
     - ``true`` or ``false`` forces tracking on or off. Left out, tracking is on
       when the pipeline being run has an ML node.
   * - ``required``
     - ``false``
     - ``true`` aborts the run if tracking cannot start; ``false`` logs a warning
       and runs without it.
   * - ``path``
     - see below
     - Directory that holds the experiments and the model registry.
   * - ``promotion_policy``
     - none
     - What a version needs to reach production (see `Model Registry`_).
   * - ``gc``
     - none
     - What ``ducta model gc`` keeps: ``max_versions_per_model``,
       ``model_retention_days``.

Without ``path``, each pipeline keeps its tracking next to its data, in
``<paths.output>/<env>/<schema>/<folder>/experiment_tracking`` and
``.../model_registry`` — for the pipeline ``ml.student_risk``, that is
``data/dev/ml/student_risk/``. An environment overrides only the keys it writes: the
``promotion_policy`` of the base project still applies in ``prod`` below.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # ducta.toml
         version = 2
         project = "churn"

         [paths]
         input = "data"
         output = "data"

         [settings.mlops]
         path = "models"
         required = false
         promotion_policy = {metric = "val_auc", compare_to = "current_production", min_delta = 0.0}

         [environments.dev.settings.mlops]
         enabled = false

         [environments.prod.settings.mlops]
         required = true

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: churn
         paths: {input: data, output: data}
         settings:
           mlops:
             path: models           # one registry for every pipeline of the project
             required: false
             promotion_policy: {metric: val_auc, compare_to: current_production, min_delta: 0.0}
         environments:
           dev:
             settings: {mlops: {enabled: false}}    # fast iteration, no tracking
           prod:
             settings: {mlops: {required: true}}    # no tracking, no run

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "version": 2,
           "project": "churn",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "settings": {
             "mlops": {
               "path": "models",
               "required": false,
               "promotion_policy": {
                 "metric": "val_auc",
                 "compare_to": "current_production",
                 "min_delta": 0.0
               }
             }
           },
           "environments": {
             "dev": {
               "settings": {
                 "mlops": {
                   "enabled": false
                 }
               }
             },
             "prod": {
               "settings": {
                 "mlops": {
                   "required": true
                 }
               }
             }
           }
         }

.. note::

   The flat keys ``settings.mlops_enabled``, ``settings.mlops_required`` and
   ``settings.mlops_path`` still work, as aliases of ``mlops.enabled``,
   ``mlops.required`` and ``mlops.path``. Both forms with different values are an
   error that names them: which one wins would be a guess. ``mlops.storage_path`` is
   where ``ducta experiment``/``ducta model`` look when no ``path`` resolves. Any
   other key is an error; the backend and its tuning are the environment variables
   below.

**Tuning knobs, through the environment.** The retention, buffering, retry and
backend options of the MLOps module are read from environment variables by
``ducta experiment``, ``ducta model`` and the API, not from the project file:

.. list-table::
   :widths: 38 20 42
   :header-rows: 1

   * - Variable
     - Default
     - Meaning
   * - ``DUCTA_MLOPS_BACKEND``
     - ``local``
     - ``local``, ``databricks`` or ``distributed``.
   * - ``DUCTA_MLOPS_PATH``
     - ``./mlops_data``
     - Root of experiments, registry and artifacts for ``ducta experiment`` and ``ducta model``.
   * - ``DUCTA_MLOPS_MODEL_RETENTION_DAYS``
     - ``90``
     - Versions younger than this are kept by GC (``settings.mlops.gc`` overrides it).
   * - ``DUCTA_MLOPS_MAX_VERSIONS``
     - ``100``
     - Newest versions kept per model by GC (``settings.mlops.gc`` overrides it).
   * - ``DUCTA_MLOPS_METRIC_BUFFER_SIZE``
     - ``100``
     - Metrics buffered in memory before flushing to disk.
   * - ``DUCTA_MLOPS_AUTO_FLUSH``
     - ``true``
     - Flush metric buffers at the end of a run.
   * - ``DUCTA_MLOPS_CIRCUIT_BREAKER``
     - ``false``
     - Protect the system during backend outages.
   * - ``DUCTA_MLOPS_REGISTRY_PATH`` / ``DUCTA_MLOPS_TRACKING_PATH``
     - ``model_registry`` / ``experiment_tracking``
     - Sub-folders of the root above for the model registry and for experiment tracking.
   * - ``DUCTA_MLOPS_ENABLE_RETRY``
     - ``true``
     - Retry a failed storage call.
   * - ``DUCTA_MLOPS_MAX_RETRIES`` / ``DUCTA_MLOPS_RETRY_DELAY``
     - ``3`` / ``1.0``
     - Attempts (at least 1) and seconds before the first retry.
   * - ``DUCTA_MLOPS_MAX_ACTIVE_RUNS``
     - ``100``
     - Runs a process may have open at once; one more is refused.
   * - ``DUCTA_MLOPS_AUTO_CLEANUP``
     - ``true``
     - When that limit is reached, drop the runs that went stale first, then refuse.
   * - ``DUCTA_MLOPS_STALE_RUN_AGE``
     - ``3600``
     - Seconds an open run may sit untouched before it counts as stale.
   * - ``DATABRICKS_CATALOG`` / ``DATABRICKS_SCHEMA`` / ``DATABRICKS_VOLUME``
     - ``main`` / ``ml_tracking`` / ``mlops_artifacts``
     - Unity Catalog location for the Databricks backend.

The upper-case spelling (``DUCTA_MLOPS_PATH``) is accepted as well.

MLflow tracking (optional)
~~~~~~~~~~~~~~~~~~~~~~~~~~

With the ``mlops`` extra installed, ``settings.mlflow`` also records every run, node,
metric and model in MLflow (version 3.15 or later):

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # ducta.toml
         version = 2
         project = "churn"

         [paths]
         input = "data"
         output = "data"

         [settings.mlflow]
         enabled = true
         experiment_name = "churn"
         tracking_uri = "sqlite:////srv/mlflow/mlflow.db"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: churn
         paths: {input: data, output: data}
         settings:
           mlflow:
             enabled: true
             experiment_name: churn
             tracking_uri: sqlite:////srv/mlflow/mlflow.db   # or http://mlflow.internal:5000

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "version": 2,
           "project": "churn",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "settings": {
             "mlflow": {
               "enabled": true,
               "experiment_name": "churn",
               "tracking_uri": "sqlite:////srv/mlflow/mlflow.db"
             }
           }
         }

``DUCTA_MLFLOW_ENABLED=true|false`` in the environment overrides ``mlflow.enabled``.

Use a database or a tracking server for ``tracking_uri``. MLflow 3 keeps the local
folder store (``tracking_uri: mlruns``, ``file://...``) only in maintenance mode and
refuses it by default; Ducta still accepts one, so runs already recorded there stay
readable, and says so with a warning. Convert such a folder with
``mlflow migrate-filestore``, or set ``MLFLOW_ALLOW_FILE_STORE=false`` to have MLflow
refuse it. A ``tracking_uri`` without a scheme (``mlruns``) is placed under
``<paths.output>/<env>/``; one with a scheme (``sqlite:///``, ``http://``) is used as
written. Without ``tracking_uri``, MLflow uses ``./mlflow.db`` in the working directory.

Writing an ML Pipeline
----------------------

The split, the hyperparameters and the model version live in the pipeline file, so a
data scientist changes an experiment without touching Python — and Ducta makes sure
the Python actually uses them.

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/churn.toml
         type = "ml"
         requires_dates = false
         model_version = "1.0"

         [hyperparams]
         n_estimators = 200
         max_depth = 8

         [split]
         method = "stratified"
         stratify_col = "churned"
         test_size = 0.2
         seed = 42

         [nodes.build_features]
         run = "churn.features:build_features"
         ml_stage = "feature_engineering"
         outputs = [
             "ml.churn.features",
         ]

         [nodes.build_features.inputs]
         customers = "silver.crm.customers"

         [nodes.train]
         run = "churn.model:train"
         ml_stage = "training"
         outputs = [
             "ml.churn.metrics",
         ]

         [nodes.train.hyperparams]
         max_depth = 6

         [nodes.train.inputs]
         features = "ml.churn.features"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/churn.yaml
         type: ml
         requires_dates: false
         model_version: "1.0"
         hyperparams: {n_estimators: 200, max_depth: 8}
         split: {method: stratified, stratify_col: churned, test_size: 0.2, seed: 42}
         nodes:
           build_features:
             run: churn.features:build_features
             ml_stage: feature_engineering
             inputs: {customers: silver.crm.customers}
             outputs: [ml.churn.features]
           train:
             run: churn.model:train
             ml_stage: training                 # bound to apply the split above
             hyperparams: {max_depth: 6}        # merged over the pipeline's
             inputs: {features: ml.churn.features}
             outputs: [ml.churn.metrics]

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "type": "ml",
           "requires_dates": false,
           "model_version": "1.0",
           "hyperparams": {
             "n_estimators": 200,
             "max_depth": 8
           },
           "split": {
             "method": "stratified",
             "stratify_col": "churned",
             "test_size": 0.2,
             "seed": 42
           },
           "nodes": {
             "build_features": {
               "run": "churn.features:build_features",
               "ml_stage": "feature_engineering",
               "inputs": {
                 "customers": "silver.crm.customers"
               },
               "outputs": [
                 "ml.churn.features"
               ]
             },
             "train": {
               "run": "churn.model:train",
               "ml_stage": "training",
               "hyperparams": {
                 "max_depth": 6
               },
               "inputs": {
                 "features": "ml.churn.features"
               },
               "outputs": [
                 "ml.churn.metrics"
               ]
             }
           }
         }

.. code-block:: python

   # churn/model.py
   from ducta.mlrun import split_dataframe

   def train(features, ml_context=None):
       df = features.toPandas()
       # The split declared in the pipeline file — never a second copy in code.
       train_df, test_df = split_dataframe(df, ml_context.split, ml_context=ml_context)
       model = fit(train_df, **ml_context.hyperparams, random_state=ml_context.node_seed)
       ...

**Where each value comes from.** A ``split``, ``hyperparams`` or ``model_version``
written on a node overrides the pipeline's (hyperparameters are merged key by key).
A run's ``--hyperparams`` and ``--model-version`` override both, for that run.

**Who must apply the split.** A node with its own ``split:``, and a node with
``ml_stage: training`` or ``evaluation`` under a pipeline ``split:``. Other nodes (feature
engineering) receive ``ml_context.split`` too but are not bound by it. A bound node
that finishes without calling ``split_dataframe`` (or ``kfold_splits``) with its
``ml_context`` **fails before its output is written** — its model would have been
fitted and scored on a partition nobody declared. ``settings.split_enforcement: warn``
lets the run continue with a warning instead.

**Checked before anything runs.** ``ducta config validate`` reports, with file and line:
an unknown key in a ``split`` (``stratify_column``), a ``stratified`` split without
``stratify_col``, an unknown ``ml_stage`` (``trainning`` — which would quietly free a
node from the split), a pipeline ``split`` that no node is bound to apply, and a bound
node whose function has no ``ml_context`` parameter to receive it.

**See what each node will get:**

.. code-block:: bash

   ducta config show --ml --pipeline churn

.. code-block:: text

   churn:
     type: ml
     split_enforcement: error
     split: {method: stratified, stratify_col: churned, test_size: 0.2, seed: 42}
     nodes:
       build_features: {ml_stage: feature_engineering, split_from: pipeline, must_apply_split: false, ...}
       train:          {ml_stage: training, split_from: pipeline, must_apply_split: true,
                        hyperparams: {n_estimators: 200, max_depth: 6}, model_version: '1.0'}

**What the run certificate proves.** Each ML node's entry carries an ``ml`` block:
the split it was given, where it was declared (``node`` or ``pipeline``), whether it was
bound to apply it, **whether it did**, its model version and its hyperparameters. The
split is recorded as applied only when the node really called ``split_dataframe``.

**MLflow.** A model, metric or artifact that fails to reach MLflow is logged as an
error. With ``settings.mlflow.required: true`` (or ``mlops.required: true``) it fails
the node instead, so a run never reports success without the model it was meant to log.

Tracking Inside a Node
----------------------

For an ``ml``-type pipeline, Ducta creates the experiment and run for you and
delivers everything a node needs through a typed ``ml_context`` argument (an
``MLNodeContext``). You just read the tracking handles from it and
log — no ``init``/``get_context`` calls:

.. code-block:: python

   from typing import Any, Optional
   from ducta import MLNodeContext   # typed, but ml_context also works as a dict


   def train(training_data: Any, ml_context: Optional[MLNodeContext] = None) -> Any:
       ml_context = ml_context or {}

       # Reproducibility + hyperparameters are supplied by Ducta
       seed = ml_context.get("node_seed", 42)
       params = {"n_estimators": 100, **(ml_context.get("hyperparams") or {})}

       model = my_trainer.fit(training_data, random_state=seed, **params)
       f1 = my_evaluator.score(model)

       # Log to the auto-created run, if MLOps is active for this pipeline
       mlops = ml_context.get("mlops_context")
       run_id = ml_context.get("mlops_run_id")
       if mlops and run_id and getattr(mlops, "experiment_tracker", None):
           tracker = mlops.experiment_tracker
           for key, value in params.items():
               tracker.log_parameter(run_id, key, value)
           tracker.log_metric(run_id, "f1", f1)

       return model

.. note::
   The run is opened before your node runs and closed after it returns
   (``COMPLETED`` on success, ``FAILED`` on exception) — you never manage its
   lifecycle. :doc:`tutorials/mlops` builds a complete pipeline around a node
   like this one.

Training in One Call
--------------------

Every training node repeats the same six steps: take the declared split, search the
declared hyperparameter space, evaluate on the held-out rows, compare with a trivial
baseline, log the metrics, register the model. ``ducta.mlrun.train_with_search`` is those
steps, so the node is only the model:

.. code-block:: python

   from sklearn.ensemble import RandomForestClassifier
   from ducta.mlrun import train_with_search


   def train(features, ml_context=None):
       df = features.toPandas()
       result = train_with_search(
           RandomForestClassifier(),
           df.drop(columns="churned"),
           df["churned"],
           ml_context,
           task="classification",           # the objective (val_auc) is in hyperparams.yaml
           baseline_metric="auc",           # the gate: beat the trivial predictor...
           min_delta=0.05,                  # ...by at least this much
           name="churn_model",              # registers the model; leave out to skip
       )
       return result.metrics_frame()

What comes from the pipeline file, and what an argument overrides:

.. list-table::
   :widths: 28 72
   :header-rows: 1

   * - Value
     - Where it comes from
   * - The split
     - ``ml_context.split``. Inside a Ducta run it is required: falling back to a plain
       random split would silently drop a declared stratification, so a missing one is an
       error. Outside a run it falls back to a random 80/20.
   * - The search space
     - ``ml_context.hyperparams_config`` (``algorithm: grid`` or ``random``), or the
       ``param_grid`` argument. With neither, the estimator is fitted once with
       ``ml_context.hyperparams``. A ``bayesian`` search drives whole runs; use
       ``ducta start --search`` for it.
   * - What the run fixes
     - A hyperparameter the run was given (``--hyperparams``, a ``--sweep`` run or a
       ``--search`` trial) is **not searched**: the model gets that value, and the search
       inside the node covers only the parameters left free. When the run fixes the whole
       space, as a ``--search`` trial does, the node cross-validates that one point and
       reports its score. The values the model really has are in ``best_params`` and in the
       registered version.
   * - Folds and seed
     - ``ml_context.cv_folds`` and ``ml_context.node_seed`` (deterministic per node).
   * - The scorer
     - ``scoring``, or the objective's ``metric`` in the search configuration, named as
       the pipeline names it: ``val_auc``, ``auc`` or ``roc_auc`` score ROC AUC;
       ``val_f1``/``f1``, ``accuracy``, ``precision``, ``recall``, ``rmse``, ``mae``,
       ``mse`` and ``r2`` work the same way (macro-averaged on a multiclass target),
       and any sklearn scorer name passes as it is. Any other name is a
       ``ConfigurationError`` that lists these, before anything is fitted.

The metrics carry the partition they were measured on, as a node of your own names
them: ``test_accuracy``, ``test_f1``, ``test_precision``, ``test_recall`` and, for a
binary target with ``predict_proba``, ``test_auc`` (classification), or ``test_rmse``,
``test_mae`` and ``test_r2`` (regression). When the split declares ``val_size``, the
same metrics are measured on the validation rows as ``val_*``. The objective's score
(``val_auc`` for the objective ``val_auc``) is the validation partition's when there is
one, else the cross-validated score, which is also logged as ``best_cv_score``. A
``--sweep`` or ``--search`` ranks trials on it; it never reads a ``test_*`` metric.

``baseline_metric`` (``auc``, ``f1``, ``mae``…) is compared on the validation rows when
there are some, else on the test rows, with the trivial predictor's score
(``baseline_auc`` is 0.5). A name the model is not scored on is a
``ConfigurationError``; a gate that fails raises ``ValueError`` before anything is
registered.

``result.partition_frame(frame)`` adds a column saying which rows trained the model and
which did not; see ``tag_partitions`` below.

The Search Configuration
------------------------

``ducta start --search`` and ``train_with_search`` read the pipeline's
``hyperparams_config``: ``{path: hyperparams.yaml, key: churn_model}``, or just the key
when ``settings.hyperparams_config_path`` names the file. The file is versioned with the
project; ``ml_basic`` ships one:

.. code-block:: yaml

   # hyperparams.yaml
   churn_model:
     algorithm: random                          # grid | random | bayesian
     n_trials: 6                                # default: grid 1, random 30, bayesian 50
     cv_folds: 5
     objective: {metric: val_auc, type: maximize}   # or minimize
     search_space:
       max_depth: {min: 3, max: 12}             # a range: whole numbers if min and max are
       learning_rate: {min: 0.001, max: 0.3, log: true}
       n_estimators: [50, 100, 200]             # a list of values
       kernel: [linear, rbf]
       gamma:                                   # only searched with the parent's value
         depends_on: {param: kernel, mapping: {linear: [scale], rbf: [0.01, 0.1, 1.0]}}

A ``search_space`` entry is a list of values, a range ``{min, max}`` (``min`` below
``max``, with ``step`` above zero and ``log: true``, whose ``min`` must be above zero), or
a ``depends_on`` condition whose ``mapping`` gives the values for each value of its parent
(one level only). Anything else is an error that names the parameter.

**Checked before anything runs.** ``ducta check`` loads the search the pipeline names and
reports what it does not understand as an error: an unknown key (``trials`` — did you
mean ``n_trials``?), ``n_trials`` below 1 (``0`` used to become 30), ``cv_folds`` below 2,
``objective.type`` other than ``maximize``/``minimize``. ``objective.type`` is **never
assumed**: ``--search``, and a ``--sweep`` ranked by a metric, refuse to start without it
(a missing objective used to rank as "minimize", so a sweep ranked by ``val_auc`` named
its worst run the best). It warns about what loads but does not do what was meant: an
objective on a ``test_*`` metric; ``type: minimize`` on a scikit-learn ``neg_*`` score
(higher is better there); a ``hyperparams`` name one letter off a ``search_space`` name
(``max_dept``/``max_depth``) — the model would get both — and a number written as text.

``ducta init`` writes the file's editor schema to ``.ducta/schema/hyperparams.json``;
start the file with ``# yaml-language-server: $schema=.ducta/schema/hyperparams.json``.
``ducta config show --ml`` shows what a search would run:

.. code-block:: text

   search:
     from: hyperparams.yaml:churn_model
     algorithm: random
     runs: 6
     objective: val_auc (maximize)
     cv_folds: 5
     searched: [max_depth, n_estimators]
     kept_from_hyperparams: {class_weight: balanced}   # every run keeps these

A random search over a space with conditions can
propose combinations that do not go together, and says so: use ``grid`` or ``bayesian``
there. ``bayesian`` uses Optuna (in the ``mlops`` extra); ``pruner`` (``median``, ``hyperband`` or ``none``),
``storage`` and ``study_name`` are passed to its study, so a study kept in ``storage``
resumes. Point ``objective.metric`` at a validation metric the run logs
(``val_<metric>``), never a test one.

Which Rows Did the Model See?
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A table of predictions over a whole dataset mixes rows the model trained on with rows it
never saw, and a score computed over all of them is not a held-out score.
``ducta.mlrun.tag_partitions`` labels each row with the partition it fell in:

.. code-block:: python

   from ducta.mlrun import split_dataframe, tag_partitions

   train, test = split_dataframe(df, ml_context.split, ml_context=ml_context)
   scored = tag_partitions(df.assign(prediction=model.predict(X)), train, test)
   scored.groupby("split")["prediction"].mean()

Rows are matched by index label, which the pandas split keeps, so the index must be
unique. ``names=`` and ``column=`` rename the labels (default ``train``/``test``, or
``train``/``val``/``test`` for three partitions).

Where a Model Is Saved
----------------------

``persist_model`` registers the model in the registry when the run is tracked; if the
registration fails, the node fails with the reason (the model is not quietly saved
elsewhere while serving keeps the previous version). The name follows the registry's rule
(letters, digits, ``_``, ``-``, ``.``) either way. With tracking off (``mlops.enabled: false``) it writes a local file instead:
``models/<name>/<version>/model.pkl``, with ``models/<name>/latest.txt`` pointing at the
newest. ``<version>`` is the run id; when there is none it is the ``model_version`` label
followed by a UTC timestamp, or the timestamp alone. Every call gets its own directory, so
iterating in a ``dev`` environment never overwrites the model you trained a minute ago.

A retrain that produces the same artifact, byte for byte (same data, code and
hyperparameters), is not registered again: ``persist_model`` returns the version that
already holds it (``unchanged: True``) and the log says "unchanged: same artifact as
vN". Each trial of a ``--search`` or ``--sweep`` is registered with the tag
``sweep_id``, stays in staging, and ``ducta model list`` marks it ``trial``. When the
search ends it names the best version and, when it beats the version in Production
(by the objective's direction), the command that promotes it::

   Best model: churn-model v6 (val_auc=0.9411) · promote it with: ducta model promote churn-model 6 production -e dev

When it does not, it says so instead: ``Best trial: churn-model v6 (val_auc=0.9411)
does not beat Production v2 (0.9556): nothing to promote``. The runs of a sweep are
listed with ``ducta experiment runs <pipeline> --sweep <sweep_id> -e <env>``.

At the end of every run, after the execution summary, one line per model the run
registered says where the version went and its validation score::

   Model churn-model v2 → Production · val_auc 0.935

A model is pickled by default, and a pickle needs ``trust_artifact: true`` to be scored.
``persist_model(..., framework="xgboost", native=True)`` (or ``"lightgbm"``) writes the
framework's own format — ``.json`` or ``.txt`` — which loads without executing anything,
so it needs no trust. The model that is scored is then the framework's ``Booster``: for
``binary:logistic`` its ``predict`` returns probabilities, where an sklearn wrapper's
``predict`` returns labels. That difference is why ``native`` is opt-in.

Comparing Runs
--------------

.. code-block:: bash

   ducta experiment list --env dev
   ducta experiment runs churn_model --env dev                # by pipeline name, or id
   ducta experiment runs churn_model --env dev --sweep search-20261210054811-c7976b
   ducta experiment compare --last 3 --experiment churn_model --env dev
   ducta experiment compare 8f53f5d1 257df624 --env dev       # run ids, or prefixes

An ML pipeline's experiment is named after the pipeline. ``runs`` shows each run's
validation (then test) metrics as columns and, for a trial, its search id; ``--sweep``
keeps only one search's trials. ``compare`` lays the parameters and final metrics of the
runs side by side, so the effect of a hyperparameter is a column you read. See
:doc:`cli_usage` for every flag.

One Table of All Your Runs
--------------------------

``experiment runs`` and ``compare`` are for a terminal. A table of every run is easier to
rank, filter and share. ``ducta.mlrun.run_summary`` builds it: one row per
tracked run, joined with the model that run registered and with its run certificate.

.. code-block:: python

   # churn/runs.py
   from ducta.mlrun import run_summary

   def runs(ml_context=None):
       table = run_summary(ml_context, pipeline="churn_model")
       return table.sort_values("metric_val_auc", ascending=False)

A pipeline of its own writes it as a dataset, so *you* choose where and how it is kept —
``parquet``, ``delta``, ``csv`` or ``json`` — in the catalog, like any other dataset.
``ducta init project --type ml`` creates exactly this, as ``churn_runs`` and
``gold.churn.runs``:

.. code-block:: yaml

   # catalog/gold.yaml
   gold.churn.runs:
     format: parquet        # or delta, csv, json

.. code-block:: yaml

   # pipelines/churn_runs.yaml
   type: ml
   nodes:
     runs:
       run: pipelines.churn:runs
       outputs: [gold.churn.runs]

.. code-block:: bash

   ducta start -e dev -p churn_model --sweep sweep.yaml
   ducta start -e dev -p churn_runs          # rebuilds gold.churn.runs

.. list-table::
   :widths: 28 72
   :header-rows: 1

   * - Columns
     - What they hold
   * - ``run_id``, ``pipeline``, ``status``, ``started_at``, ``duration_seconds``
     - The tracked run. ``sweep_id`` groups the runs of one ``--sweep``.
   * - ``param_*``
     - The run's hyperparameters and split, one column each. A parameter that is a
       number in some runs and text in others is text, so the table can be written as
       parquet or Delta.
   * - ``metric_*``
     - The run's final metrics. A run whose metrics were only recorded on its model (a run
       from before ``persist_model`` logged them to the run) takes them from the model.
   * - ``model_name``, ``model_version``, ``model_stage``, ``artifact_sha256``
     - The registered model version this run produced; empty when it registered none.
   * - ``code_hash``, ``data_hash``, ``split_applied``, ``git_commit``
     - What the run's certificate attests, copied onto the run: a digest of the code of its
       nodes, a digest of its input datasets, and whether the declared split was applied.
   * - ``certificate_id``
     - The run's certificate: ``ducta certify show --run-id <certificate_id>``. Pass
       ``certificates_dir`` to ``run_summary`` to also fill ``certificate_ok``, which
       says whether that certificate is on disk and unaltered.

A column no run has a value for is left out. The pipeline that builds the table reads the
tracking store of the others, so they must share ``settings.mlops.path`` (the template
sets one per environment). Outside a pipeline, pass the path itself:
``run_summary(pipeline="churn_model", mlops_path="data/dev/mlops")``.

The same table is in the app, under **Models › Experiments › All runs**: every run in one
sortable table, with its final metrics first, then the hyperparameters that differ between
runs (**Show all** adds the ones every run shares), the model it registered and whether its
certificate is intact. Tick runs to compare them, open one for its **Evidence** (certificate,
model, code and data hash, whether the split was applied), or download every column as
**CSV**. The server exposes it as ``GET /api/mlops/run-table``.

Model Registry
--------------

The Ducta registry provides version-controlled model management. Newly registered models start in the **Staging** stage by default.

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Stage
     - Description
   * - ``Staging``
     - Default stage. Used for validation and testing.
   * - ``Production``
     - Active model serving live predictions.
   * - ``Archived``
     - Deprecated versions. Eligible for garbage collection.

**See what is registered:**

.. code-block:: bash

   ducta model list --env prod                 # every model, its versions and stages
   ducta model show sales_predictor --env prod # the newest: metrics, schema, lineage
   ducta model show sales_predictor --version 3 --env prod

**The promotion policy.** ``settings.mlops.promotion_policy`` is the gate a version
passes to reach production, checked when the project loads (a misspelled key is an
error):

.. code-block:: yaml

   settings:
     mlops:
       promotion_policy: {metric: val_auc, compare_to: current_production, min_delta: 0.0}

``compare_to`` is ``current_production`` (beat the model in production by ``min_delta``)
or ``baseline`` (beat ``baseline_<metric>`` logged with the model);
``higher_is_better`` and ``require_schema_match`` refine it. A candidate passes when
its improvement is at least ``min_delta``: with the default ``0.0`` a retrain that only
ties the model in production replaces it. Set ``min_delta`` above zero to require a
real improvement.

**Promotion from the training node:** ``persist_model(..., promote="production")`` (and
``train_with_search(..., promote="production")``) promotes through that policy. A
candidate it refuses stays in staging and the result says why
(``promoted_to: None``, ``promotion_refused``); the node does not fail unless your code
decides so. A trial of a ``--sweep`` or ``--search`` is registered, never promoted:
promote the best one afterwards. The run certificate names every version a node
registered (``nodes[].ml.registered``).

**Promotion (CLI):**

.. code-block:: bash

   # ducta model promote <name> <version> <staging|production|archived> --env ENV
   # <version> is the whole number the registry assigned (3 or v3), not a semantic version
   ducta model promote sales_predictor 3 production --env prod

   # Clean up old versions past the retention window
   ducta model gc --dry-run --env prod

``--env`` finds the registry of that environment (its ``settings.mlops.path``) and
its promotion policy; without it, ``ducta model`` looks in ``./mlops_data`` and
applies the base project's policy. ``gc`` keeps the newest ``max_versions_per_model``
versions of each model, any younger than ``model_retention_days``, the one in
Production, and any a pipeline pins (``model: {version: N}``: deleting it would stop
that pipeline), as ``settings.mlops.gc`` sets them:

.. code-block:: yaml

   settings:
     mlops:
       gc: {max_versions_per_model: 10, model_retention_days: 180}

Promotion to ``production`` is checked against your promotion policy; use
``--force`` to bypass it (the bypass is audit-logged). See :doc:`cli_usage` for
the full ``ducta model`` and ``ducta experiment`` command reference.

**The audit log.** Every registration, promotion, refused promotion and deletion
(including the ones ``gc`` makes) is recorded with who did it and why. From the
web UI, that is the signed-in user, and a forced promotion asks for a reason. The
Models page shows it under each model's *History*; it also files each model under
the version that is in Production (a retrain the policy refused stays in Staging,
with the refusal next to it), checks the policy before you promote, and does not
offer to delete the version in Production: promote another version first.

Retraining on Drift
-------------------

A scoring pipeline can name the training pipeline Ducta runs when its checks fail:

.. code-block:: yaml

   # pipelines/score.yaml
   type: ml
   retrain: {run: train, when: [prediction_drift], cooldown: 1d}

After a scoring run in which a check named in ``when`` failed — whatever its severity,
and also when the gate blocked the run — Ducta runs ``train`` in the same environment.
Its certificate says what started it (``triggered_by``: the scoring run, its pipeline
and the checks), and the new model reaches production only through the promotion
policy: a retrain that does not beat production leaves production alone.

* ``run`` must be a ``type: ml`` pipeline of the project, not the pipeline itself, and
  without a ``retrain`` of its own (no chains of retrains).
* ``when`` defaults to ``[prediction_drift]``.
* ``cooldown`` (``90s``, ``30m``, ``6h``, ``2d``): not again until this long after the
  training pipeline last succeeded, or after the last retrain, whatever its outcome — a
  retrain whose model the policy refused does not run again on the next scoring run.
* Never from a ``--reproduce``, a sample run or a sweep/search trial.

``ducta start`` reports what happened, and exits non-zero when the retrain did not
succeed (failed, gate-blocked or skipped). From Python, the run's result carries it
(``result.retrain``, also in ``result.to_dict()``); a run started from the web UI logs it
in the execution log, and the training run has its own certificate.

Continuous Integration
----------------------

``ducta init project --type ml`` (and ``--type ml-scoring``) write
``.github/workflows/ml.yml`` and a ``staging`` environment. A pull request runs
``ducta check -e staging`` and the node tests (``pytest tests`` when there are any) —
never the training, so an unreviewed branch cannot promote its model. A push to
``main`` (or a manual run) also runs the training pipeline — whose model is promoted
only through the policy — and the scoring pipeline, and keeps the run certificates as
an artifact. The templates keep one registry per environment
(``mlops.path: ${paths.output}/${env}/mlops``, so a model trained in ``dev`` is never
seen or promoted in ``prod``), except that ``staging`` and ``prod`` share
``${paths.output}/shared/mlops``: the promotion gate in CI compares against the real
production model. On a CI runner, point that path at storage the runner shares with
production; otherwise every CI run starts from an empty registry and each model it
trains is "the first".

Serving a Model
---------------

A node with ``ml_stage: serving`` scores data with a registered model. It names the
model; Ducta resolves it, verifies it and hands it over loaded:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # pipelines/score.toml
         type = "ml"
         requires_dates = false

         [nodes.score]
         ml_stage = "serving"
         outputs = [
             "gold.crm.churn_scores",
         ]

         [nodes.score.model]
         name = "churn_clf"
         stage = "production"
         trust_artifact = true
         features = [
             "tenure",
             "spend",
         ]
         output_col = "churn_score"
         method = "predict_proba"

         [nodes.score.inputs]
         customers = "silver.crm.customers"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # pipelines/score.yaml
         type: ml
         requires_dates: false
         nodes:
           score:
             ml_stage: serving
             model:
               name: churn_clf
               stage: production           # or version: 3
               trust_artifact: true        # required for a pickle/joblib (sklearn) model
               features: [tenure, spend]   # default: the model's registered input schema
               output_col: churn_score     # default: prediction
               method: predict_proba       # predict | predict_proba | decision_function | score_samples
             inputs: {customers: silver.crm.customers}
             outputs: [gold.crm.churn_scores]

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "type": "ml",
           "requires_dates": false,
           "nodes": {
             "score": {
               "ml_stage": "serving",
               "model": {
                 "name": "churn_clf",
                 "stage": "production",
                 "trust_artifact": true,
                 "features": [
                   "tenure",
                   "spend"
                 ],
                 "output_col": "churn_score",
                 "method": "predict_proba"
               },
               "inputs": {
                 "customers": "silver.crm.customers"
               },
               "outputs": [
                 "gold.crm.churn_scores"
               ]
             }
           }
         }

Without ``run``, the built-in scorer applies the model to the node's single input
and adds ``output_col`` — on a pandas or a Spark DataFrame (``mapInPandas``; on
Spark 3 with Java 21+, where Arrow cannot run, a slower row-based path). With
``run``, your function receives the model:

.. code-block:: python

   def score(customers, ml_context=None):
       model = ml_context.model                      # loaded once per run
       ref = ml_context.model_ref                    # which model, exactly
       ...                                           # ref.local_path for frameworks
                                                     # Ducta does not load itself

**One version per run.** ``stage: production`` is resolved when the run starts, and
every node naming it in that run gets that version, even if a promotion lands
mid-run. The next run resolves it again.

**No model yet.** When no version holds the stage, ``ducta start`` stops before Spark
starts (exit 2) with the same message as ``ducta check``, and, when the pipeline
has a ``retrain.run``, the command that trains it: ``train it first: ducta start
-e dev -p train``. Not when a pipeline that runs first in the same chain may
register it.

**Output type.** In batch the scorer infers the prediction's Spark type from one
row; ``output_type: double | long | string | boolean`` sets it instead.

**A Spark ML model.** Register the directory ``model.save(path)`` writes, with
``framework: spark-mllib``. It loads without unpickling anything, scores with
``model.transform`` (its pipeline assembles its own features, so ``features`` is
not used) and supports ``method: predict`` or ``predict_proba``. It is read from
the registry's own storage, so a cluster can read it too.

**On a stream.** A ``kind: stream`` node takes the same block under ``stream:``:

.. code-block:: yaml

   score_events:
     kind: stream
     stream:
       input: {format: kafka, options: {subscribe: events, kafka.bootstrap.servers: "broker:9092"}}
       output: {format: delta, path: "${paths.output}/${env}/scored_events"}
       model: {name: fraud, stage: production, trust_artifact: true, output_type: double}
       streaming: {trigger: 30 seconds}

Without a ``transform`` the built-in scorer applies the model to each
micro-batch; a transform declared with an ``ml_context`` parameter receives the
model instead (``def score(df, params, ml_context=None)``). The model is resolved
when the query starts and kept for its lifetime — a restart resolves the stage
again — and the pipeline status lists it under ``served_models``. A stream cannot
be sampled, so its prediction type is ``double`` unless ``output_type`` says
otherwise. Scoring a stream needs Arrow (``mapInPandas``): Spark 3 on Java 21+
cannot run it, and the node says so.

**From MLflow.** ``model: {source: mlflow, uri: "models:/churn_clf@champion"}`` (or
``models:/churn_clf/3``) resolves the alias to a version through
``settings.mlflow.tracking_uri`` and loads it as a pyfunc model (``method: predict``).

**What is checked.** A pickle-based model (sklearn, joblib, pickle) loads only with
``trust_artifact: true``: loading it runs its contents. The registry records each
artifact's SHA-256 at registration, and a copy that no longer matches is refused.
``ducta config validate`` warns when the model does not resolve yet — a chain may
register it in an earlier pipeline.

**What the certificate proves.** The node's ``ml.model`` entry records the source,
name, the version the run pinned, the stage it was resolved from and the artifact's
hash; ``ducta certify diff`` reports when two runs scored with different models.

From a Notebook
---------------

Outside a run — a notebook, a script — a registered model and a catalog dataset load the
way a run loads them: the project is found as the CLI finds it (the current directory, or
``path=``) with the environment's overrides applied, so it is the same registry and the
same files.

.. code-block:: python

   import ducta
   from ducta.mlrun import load_model

   model = load_model("churn-model", env="dev", trust=True)   # the version in production
   v3 = load_model("churn-model", version=3, env="dev", trust=True)
   features = ducta.read_dataset("silver.churn.features", env="dev", as_pandas=True)

``load_model`` takes ``stage`` (``production`` by default) or ``version``, checks the
artifact against the hash recorded at registration, and returns the model itself. A
pickle runs code when it is loaded, so it needs ``trust=True``, as a serving node needs
``trust_artifact: true``. ``read_dataset`` reads with the dataset's format, options and
filters; the frame comes from its engine, and ``as_pandas=True`` converts a Spark one
(collecting it to this machine). An unknown name lists the catalog's datasets.

Training at Scale
-----------------

``split_dataframe`` takes a Spark DataFrame as well as a pandas one, and splits it
without collecting it to the driver — so a training set that does not fit in
memory never has to:

.. code-block:: python

   from ducta.mlrun import split_dataframe

   def train(features, ml_context=None):
       train_df, test_df = split_dataframe(features, ml_context.split, ml_context=ml_context)
       model = pipeline.fit(train_df)               # pyspark.ml
       ...

The methods keep their guarantees: ``random`` and ``group`` assign rows by a hash
of their content (or group) and the seed, so the assignment does not depend on
partitioning and a group never spans two partitions; ``stratified`` takes exactly
``test_size`` of each class; ``temporal`` cuts at the time column's quantiles.
They are the same proportions as the pandas path, not the same rows. On both
engines a row with no time (``temporal``) or no class (``stratified``: a null
``stratify_col``) is an error naming how many: filter or fill them before the split.
``kfold_splits`` still needs pandas.

Register a ``pyspark.ml`` model with ``framework="spark-mllib"`` (the directory
``model.save`` wrote); the registry checks its layout without loading it, and the
serving node scores with it on Spark. For gradient boosting,
``pip install "ducta[boost]"`` adds XGBoost; LightGBM is installed apart
(``pip install lightgbm``, see :doc:`installation`). Their native formats
(``.json``/``.ubj``, ``.txt``) load without trusting a pickle.

Lineage & Reproducibility
-------------------------

Ducta MLOps captures essential metadata automatically to ensure reproducibility:

- **Data Fingerprinting:** Generates content digests for input/output datasets.
  ``fingerprint_mode`` selects how much is covered: ``auto`` (default — the
  Delta table version, the run's incremental window, or every row of a small
  dataset), ``exact`` (order-independent digest over every row),
  ``exact_crypto`` (the same with SHA-256), ``sample`` (``fingerprint_sample_rows``
  rows chosen by content — on Spark the rows with the lowest row hash) or
  ``schema`` (schema and row count only).
  Each fingerprint records the engine and algorithm that produced it, so
  fingerprints measured differently are reported as *not comparable* rather
  than as changed data.
- **Environment Snapshot:** Records Python version, OS, installed packages, and Git commit hash for every run.
- **Config Snapshots:** A full copy of the active configuration is attached as a JSON artifact to the run.

Reliability
-----------

Registering, promoting and deleting a model write the models index once, and that
write decides the outcome. If a registration fails before it, its files are
removed; if a promotion fails, the versions keep the stage they had, so there are
never two ``Production`` versions. A process that is killed mid-way (not an error
it can handle) can still leave files that no version refers to.

One lock file serialises these operations. With local storage it lives next to the
registry, so every run that shares the folder waits its turn. With the Databricks
backend it is a file on the machine running Ducta: it does **not** coordinate two
machines or jobs, so register and promote from one place at a time.

Backend health (storage reachable, tracking server up) is checked when MLOps
initializes, and problems surface in the run logs.

Next Steps
----------

- :doc:`tutorials/mlops` - Build a complete end-to-end ML pipeline.
- :doc:`best_practices` - Standards for naming experiments and models.
