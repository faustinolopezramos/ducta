# MLOps: training, tracking, registry, serving

Needs `pip install "ducta[spark,mlops]"` (`boost` for XGBoost; LightGBM is installed apart).

## Contents
- [An ML pipeline](#an-ml-pipeline)
- [The split is enforced](#the-split-is-enforced)
- [Tracking settings](#tracking-settings)
- [Hyperparameter runs](#hyperparameter-runs)
- [Experiments and the registry](#experiments-and-the-registry)
- [Serving a model](#serving-a-model)
- [Common problems](#common-problems)

## An ML pipeline

The split, hyperparameters and model version live in the pipeline file, not in code:

```yaml
# pipelines/ml.churn.yaml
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
    ml_stage: training              # bound to apply the split above
    hyperparams: {max_depth: 6}     # merged over the pipeline's
    inputs: {features: ml.churn.features}
    outputs: [ml.churn.metrics]
```

```python
# churn/model.py
from ducta.mlrun import split_dataframe

def train(features, ml_context=None):
    df = features.toPandas()
    train_df, test_df = split_dataframe(df, ml_context.split, ml_context=ml_context)
    model = fit(train_df, **ml_context.hyperparams, random_state=ml_context.node_seed)
    ...
```

`ml_stage`: `feature_engineering`, `training`, `evaluation`, `serving`. The function
receives an `ml_context` (`split`, `hyperparams`, `node_seed`, `cv_folds`, tracking
handles, `model` for serving) when it declares that parameter.

`ducta.mlrun.train_with_search(estimator, X, y, ml_context, task=…, scoring=…,
baseline_metric=…, min_delta=…, name=…)` does split → search → evaluate → baseline gate →
log → register in one call. The scorer is named as the pipeline names it (`val_auc`,
`auc`, `roc_auc`, `val_f1`, `rmse`…; any sklearn scorer name too); anything else is a
`ConfigurationError`. Metrics come back as `test_*` and, when the split has `val_size`,
`val_*`; the objective's `val_<metric>` is the validation score (else the CV score, also
`best_cv_score`). `baseline_metric` (`auc`, `f1`, `mae`…) is gated on val (else test);
`baseline_auc` is 0.5. `split_dataframe(df, ml_context)` takes the split and seed from
the context.

## The split is enforced

A node with its own `split:`, or with `ml_stage: training|evaluation` under a pipeline
`split:`, **must** call `split_dataframe` (or `kfold_splits`) with its `ml_context`, or
it fails before its output is written. `settings.split_enforcement: warn` relaxes this.
A null `stratify_col` (stratified) or time (temporal) fails the split with the row
count: drop or fill those rows first. `ducta config validate` reports unknown split
keys, a stratified split without `stratify_col`, an unknown `ml_stage`, a split no node
applies, and a bound node without an `ml_context` parameter.

```bash
ducta config show --ml --pipeline ml.churn     # what each node will be given, and why
```

Precedence: node `split`/`hyperparams`/`model_version` over the pipeline's
(hyperparameters merge key by key); `--hyperparams`/`--model-version` override both for
one run.

## Tracking settings

```yaml
# ducta.yaml
settings:
  mlops:
    path: models              # one registry for the whole project (else per pipeline, next to its data)
    required: false           # true: a run aborts when tracking cannot start
    # enabled: auto by default (on when the pipeline has an ML node)
    promotion_policy: {metric: val_auc, compare_to: current_production, min_delta: 0.0}
  mlflow:                     # optional, also record in MLflow (3.15+)
    enabled: true
    experiment_name: churn
    tracking_uri: sqlite:////srv/mlflow/mlflow.db   # or http://mlflow.internal:5000
environments:
  dev:
    settings: {mlops: {enabled: false}}
```

`settings.mlops` (`enabled`, `required`, `path`, `promotion_policy`, `gc`,
`storage_path`) and `mlflow` are read from the project; any other `settings.mlops` key is
an error. The flat `mlops_enabled`, `mlops_required` and `mlops_path` are aliases; both
forms with different values are an error. Tuning knobs come from environment
variables (`DUCTA_MLOPS_PATH`, `DUCTA_MLOPS_BACKEND`, `DUCTA_MLOPS_MAX_VERSIONS`, …).
MLflow 3 refuses a plain folder store by default: use a database or server URI.

## Hyperparameter runs

```bash
ducta start --env dev --pipeline ml.churn --hyperparams '{"max_depth": 4}'
ducta start --env dev --pipeline ml.churn --sweep sweep.yaml          # cartesian grid
ducta start --env dev --pipeline ml.churn --search --search-trials 30 # uses hyperparams_config
```

`hyperparams_config` (in the pipeline) names a search in `hyperparams.yaml`:
`algorithm: grid|random|bayesian`, `n_trials` (>= 1), `cv_folds` (>= 2),
`objective: {metric, type: maximize|minimize}` and `search_space`. The file is strict
(unknown key, `min >= max`, a misspelt `type` are errors in `ducta check`) and has an
editor schema (`.ducta/schema/hyperparams.json`). **`objective.type` is never assumed**:
`--search`, and a `--sweep` ranked by a metric, refuse to start without it. Optimise a
**validation** metric, never a test one (`test_*` is a warning; so is minimizing a
scikit-learn `neg_*` score). `ducta config show --ml` shows what a search would run:
runs, objective and direction, searched parameters, what every run keeps from
`hyperparams`. A `hyperparams` name one letter off a `search_space` name
(`max_dept`/`max_depth`), or a number written as text, is a warning.

What each option does (`ducta start --help` keeps them to one line):

- `--sweep FILE`: list values in the YAML/JSON are expanded into their cartesian
  product; one run per combination, all tagged with one `sweep_id`.
- `--search`: a real strategy from `hyperparams_config` instead of that flat product.
  Each trial's objective value is fed back, so Bayesian search learns between trials.
  The value read is `val_<metric>` (the validation score `train_with_search` logs), else
  the bare metric name; `test_*` metrics are never read. Each trial registers its model
  tagged `sweep_id` (staging only); the search ends naming the best version and the
  `ducta model promote` command for it, only if it beats Production ("does not beat
  Production vN: nothing to promote" otherwise). `ducta experiment runs <p> --sweep <id>`
  lists the trials.
  Each trial is a whole run with its values as `--hyperparams`; `train_with_search` fits
  exactly those values (it searches only what the run left free). `hyperparams_config` is a
  key in the file at `hyperparams_config_path` (or `{path, key}`), never the search itself.
  `--search-metric` overrides `objective.metric`; `--search-trials` overrides `n_trials`.
- By default the upstream *pipelines* (`depends_on`) run once and are reused, and trials 2+
  run only the `ml_stage: training` nodes and those after them (the nodes before keep
  trial 1's outputs); `--no-sweep-reuse` recomputes everything on every trial.
- A sweep ends naming its best run when it has a metric (`--search-metric`, or the
  objective of `hyperparams_config`) and `objective.type`; a metric without a direction
  stops the sweep before its first run. Trials register their models, never promote them.
- `--sweep-parallel N` runs N trials at once, each in its own process and output
  directory. It excludes upstream reuse and does not apply to Bayesian search (each
  trial needs the previous result). Use it when training dominates the runtime.
- `--max-sweep-size N` caps how many combinations a grid may expand to (default 50).

## One table of all the runs

`ducta.mlrun.run_summary(ml_context, pipeline=…)` returns one row per tracked run of a
pipeline — `param_*`, `metric_*`, the registered model, `code_hash`, `data_hash`,
`certificate_id` — as a pandas DataFrame. A node returns it and Ducta writes it where the
catalog says (`format: parquet | delta | csv | json`, the user's choice).
`ducta init project --type ml` scaffolds it as the `<project>_runs` pipeline and
`gold.churn.runs`. Build it after training: `ducta start -e dev -p churn_runs`. The
pipeline that builds it and the one it reads must share `settings.mlops.path`. The ML
templates set one registry per environment (`${paths.output}/${env}/mlops`); `staging` and
`prod` share `${paths.output}/shared/mlops`, so CI promotes against the production model.
The app shows it as Models › Experiments › All runs, and the server as
`GET /api/mlops/run-table` (`sort_by`, `ascending`, `verify_certificates`).

## Experiments and the registry

```bash
ducta experiment list --env dev --pipeline ml.churn
ducta experiment runs churn_model --env dev [--sweep SEARCH_ID]   # name (= pipeline) or id
ducta experiment show RUN_ID --env dev --pipeline ml.churn
ducta experiment compare RUN_A RUN_B --env dev --pipeline ml.churn
ducta experiment compare --last 3 --experiment churn_model --env dev
ducta model promote churn_model 3 production --env dev --pipeline ml.churn
ducta model gc --dry-run --env dev --pipeline ml.churn
```

`ducta model list` (stage, validation score, `trial` marker per version) / `ducta model
show NAME [--version N]` read the registry (stages, metrics, schema, lineage). A retrain
that produces the same artifact is not registered again ("unchanged: same artifact as
vN"). From a notebook: `ducta.mlrun.load_model(name, stage=|version=, env=, trust=True)`
and `ducta.read_dataset(name, env=, as_pandas=True)`. In code, `persist_model(..., promote="production")` promotes
through `settings.mlops.promotion_policy` (validated at load); a refused candidate stays
in staging (`promotion_refused` in the result). A tie passes when `min_delta` is 0: set
it above 0 to require an improvement. `ducta model gc` keeps the newest
`settings.mlops.gc.max_versions_per_model`, any younger than `model_retention_days`, the
Production version and any version a node pins (`model: {version: N}`). A scoring pipeline's
`retrain: {run: train, when: [prediction_drift], cooldown: 1d}` makes Ducta run the
training pipeline when those checks fail (not from a reproduction, a sample or a trial).

Pass `--env` and `--pipeline` (or `--storage-path`): without them the commands look in
`./mlops_data`, rarely where a run wrote. Stages: `staging` (new versions), `production`,
`archived`. Promotion follows the promotion policy; `--force` bypasses it (audit-logged
— only when the user asks). `<version>` is the registry's integer (`3` or `v3`).

## Serving a model

```yaml
# pipelines/score.yaml
type: ml
requires_dates: false
nodes:
  score:
    ml_stage: serving
    model:
      name: churn_clf
      stage: production          # or version: 3; or source: mlflow + uri: "models:/churn_clf@champion"
      trust_artifact: true       # required for pickle/joblib (sklearn) models
      features: [tenure, spend]  # default: the model's registered input schema
      output_col: churn_score    # default: prediction
      method: predict_proba      # predict | predict_proba | decision_function | score_samples
    inputs: {customers: silver.crm.customers}
    outputs: [gold.crm.churn_scores]
    quality:
      prediction_contract: {column: churn_score, min: 0, max: 1}
```

Without `run:` the built-in scorer adds `output_col`. One version per run: `stage` is
resolved when the run starts. Native XGBoost/LightGBM or `spark-mllib` models load
without `trust_artifact`. `ducta init project --type
ml-scoring` shows train → promote → score.

## Common problems

| Symptom | Fix |
|---|---|
| `start` exits 2: "model '…' has no stage production in the registry" | nothing was run: train and promote it first (`train it first: ducta start -e ENV -p <retrain.run>` names the pipeline) |
| node fails: split not applied | call `split_dataframe(df, ml_context.split, ml_context=ml_context)` in the bound node |
| `ml_context` is None | the pipeline is not `type: ml`, or the function lacks the `ml_context` parameter |
| experiment/model commands find nothing | pass `--env` and `--pipeline` (or `--storage-path`) |
| model refuses to load | add `trust_artifact: true` for pickles, or persist natively (`framework="xgboost", native=True`) |
| scoring on Java 21 is slow or fails on streams | Spark 3 + Java 21 cannot run Arrow: use JDK 17 |
| MLflow file store refused | use `tracking_uri: sqlite:///…` or a server |
