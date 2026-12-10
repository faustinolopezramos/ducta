# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Ducta is **alpha**: APIs and configuration can change between minor versions. This file
lists what you need to upgrade and the headlines; the docs explain each feature and
`git log` has the detail.

## [Unreleased] - 0.4.0

Ducta becomes the engine only (the AI layer, web app and API are ducta-server), a pandas
engine with no JVM, declarative steps, streams wired by catalog name, and stricter
configuration.

### Upgrade notes

- `ducta ai`, `ducta ui`, `ducta server`, intents (`intent`, `compile`), protected
  environments and the platform APIs (query service, landing, freshness, human
  certification) moved to **ducta-server**; the old commands only say so (exit 5).
- Extras: `ai` and `monitoring` are gone, `query` is now `steps`, `land` is now `ingest`.
- Stricter configuration: unknown keys and invalid values are errors; `type` is deduced
  from the nodes; stream nodes write with `stream: {output: …}`; `--search` and a ranked
  `--sweep` need `objective.type`.
- Old quality spellings are errors: `range` takes `min`/`max`, `freshness` takes `column`,
  the summary is `quality.output.global_summary`.
- `${...}` is refused where Spark would replace it (steps, queries, rules, filters), and
  `${NAME}` refuses variables that carry a login (`*_URL`, `*_URI`, `*_DSN`, …); queries
  refuse Databricks `secret()`.
- Exit codes: Ctrl+C `130`; stopping a stream `0` (Ctrl+C), `143` (SIGTERM), `4` with a
  failed node; a second run of the same stream `7`; a mistyped `--env` `3`;
  `stream run`/`plan` on a batch pipeline `2`.
- New ML projects keep one model registry per environment; existing ones keep `mlops_path`.
- Stricter results: `stratified` refuses null labels; `range` and `prediction_contract`
  compare numeric text as numbers; `in_memory_handoff` passes on only a whole-dataset write.
- Python API: credential detection is `ducta.redaction`; `ducta.server_secrets` and
  `state.ai_dir` are gone; errors carry `exit_code`, `error_code` and `retryable`.
- `ducta.yaml` sections `alerts`, `sentinel` and `ai` are no longer read; certificates are
  schema 1.12 and no longer record `compiled_from` (older ones still verify).
- Spark: `spark_config` sets `spark.sql.shuffle.partitions`; local sessions run with
  `spark.sql.variable.substitute=false`. YAML aliases over 100,000 values are refused.
- Streams: a kafka source with `parse_json` quarantines messages that do not match its
  `json_schema` and keeps `key` (set `on_malformed: keep` for the old NULL rows; a
  kafka/console sink then needs `fail` or `keep`); a `file_stream` without `schema` is a
  plan error; a failure a restart cannot fix is no longer restarted. A parquet/json/csv
  sink with Spark's `_spark_metadata` is refused once its node writes per micro-batch:
  run `ducta stream reset` for it. A Delta sink fed by Kafka gets the new `key` column.
- Quality results change: `anomaly_detection` compares with the last runs (robust z-score)
  and, while that history builds, the mean by relative change (`max_relative_change`
  0.3) — it now fails real shifts it passed before; `drift_detection` compares number
  columns (PSI) and `min_categories` defaults to 2; `incremental_volume` uses the median
  of the last 30 passing runs; the baseline is renewed after
  `settings.quality.baseline_max_age_days` (30; `0` keeps it); `ducta profile` proposes
  no range on keys, bounds with a margin and one `duplicates` per key.
- Quality export (`quality.output.enabled`) moves to `<output>/<env>/quality/_export/`
  and uses the run's id (it wrote to `.ducta/quality/quality/` with a per-node
  `run_<time>`); `QualityReportSerializer` and `GateResultSerializer` are gone.
- ML: `train_with_search` metrics are `test_*` and, with a `val_size` split, `val_*`
  (`accuracy` is now `test_accuracy`, `auc_roc` is `test_auc`); the objective's
  `val_<metric>` is the validation score when there is one (was the CV score, still
  `best_cv_score`); an unknown `baseline_metric` or objective is a configuration error.
- ML: a retrain that produces the same artifact is not registered again (`unchanged`);
  `settings.mlops.enabled` and `mlops_enabled` with different values are an error.
- Unused methods are gone: `PipelineExecutor.get_active_streaming_execution_id` (use the
  id `run_streaming_pipeline` returns), `StreamingExecutor.active_execution_id`,
  `FileLock.is_acquired`, `CircuitBreaker.state_dict`, `ResourceManager.get_stats` and
  `get_resource_count`.

### Added

- Pandas engine (`settings.engine: pandas`): csv, json, parquet and excel with no JVM;
  `kind: ingest` from PostgreSQL, MySQL and SQL Server.
- Declarative `steps:` in transform nodes, run on Spark or pandas/DuckDB.
- Streams read and write catalog datasets; `lookups` for stream-static joins.
- `ducta stream reset` starts stream nodes from scratch; `merge.dedupe_order_by` in the
  catalog (batch and stream); kafka datasets with a `schema` are parsed, and a kafka
  sink without `value` sends each row as JSON.
- Quality files per pipeline/node; `ducta config show --quality | --ml`; richer
  `ducta.profile_dataset`; `py.typed`.
- Quality: `accepted_values` check (proposed by `ducta profile`); `anomaly_detection`
  `metrics: [mean, null_rate]`, `window`, `min_history`; `drift_detection`
  `psi_threshold`; history entries keep column metrics and failed checks.
- Ed25519-signed certificates and `ducta certify verify --require-signature`.
- ML: one `settings.mlops` block (`enabled`, `required`, `path`; the flat keys are
  aliases); `train_with_search` takes the pipeline's objective names (`val_auc`) and
  scores the validation split; `baseline_auc`; `split_dataframe(df, ml_context)`.
- ML: search trials are tagged in the registry and the search names the best version and
  its promote command; `model list` shows each version's score; `experiment runs` by
  pipeline name with metric columns and `--sweep`; `experiment compare --last N`; one
  line per registered model after the run summary.
- `ducta.mlrun.load_model` and `ducta.read_dataset` for notebooks; the `ml_basic`
  template ships a promotion policy and promotes through it.
- Cloud metadata addresses refused for every connection (`DUCTA_PRIVATE_NETWORKS=deny`
  for private ones); `ducta check` warns about broken Spark/Delta installs.

### Fixed

- Chains: a pipeline missing its dates stops the chain before anything is written.
- Streams: pipelines sharing nothing no longer lock each other; a failed stream is no
  longer reported as a success; interrupted nodes appear in the certificate; a stream
  reading a folder its upstream node writes waits for it.
- Quality: `range` compared numbers as text on pandas; missing or all-null columns gave
  raw errors or passed; quality reports could not be deleted; on Spark a validation read
  the data once per measurement (7 checks: 26 jobs, now 10, about twice as fast),
  `duplicates` released a node's cached output, and the baseline collected 100,000 rows
  to the driver.
- ML: a failed registration could leave two `Production` versions; `settings.mlops.gc`
  was refused; `model gc` could delete a pinned version.
- ML: `train_with_search` failed with the template's `val_auc` objective and ignored the
  validation split; a plain run logged `hp_*` search parameters; the node log's
  `model version` is now "pipeline model_version".
- Config: `format: query` datasets never ran; `on:` was read as `true`; steps failed on
  Spark/Databricks Connect.
- Security: SQL in a project could read the process environment (signing key included).
- CLI: errors show file and line; `-v`/`-q` work after any command; `profile` and
  `quality run` detect `.csv`/`.json`; clearer run summary and Delta messages.
- Docs: the `check` and `mlrun` README quickstarts run as written (tested), the `gate` one
  calls methods that exist; every check parameter is documented; a stream's per-batch
  quality is no longer described as absent.
- Pre-commit review: a Kafka JSON field named `key`/`timestamp`… no longer duplicates
  the Kafka column; every quarantined row has the same columns; `file_stream` honours a
  cluster's `schemaInference`; `--search` ranks error metrics (`rmse`) the right way and
  scores multiclass `f1`; `compare_to: baseline` finds `baseline_auc` for `val_auc`; a
  search trial always gets its tagged version; warnings no longer keep runs out of
  `anomaly_detection`'s series; drifted data does not renew the baseline; a Delta
  quality history takes its new columns.
- Install: `ducta[all]` on Python 3.11/3.12, the PostgreSQL driver in `ingest`, macOS
  notes for libomp and OpenMP.

## [0.3.1] - 2026-11-21

Security fixes for the API server.

### Upgrade notes

- New permissions: `data.read.protected`, `data.read.pii`, `data.write.protected`,
  `model.promote.production`.
- A reachable server with accounts in SQLite needs `ALLOW_SQLITE_WITH_ACCOUNTS=true`.
- Certificates are schema 1.11.

### Security

- **Critical:** any signed-in account could run code in the server through SQL rules
  (0.2.0 and later).
- **High:** a protected environment spelt differently (`PROD`) passed every guard.
- PII masking, server-signed certificates, secret files hidden, sensitive reads audited.

### Fixed

- `null_rate` on an empty dataset, clearer config errors, web UI fixes.

## [0.3.0] - 2026-11-16

AI-assisted pipelines, a live stream monitor, ML retraining and the server as its own
package.

### Upgrade notes

- Two packages: `ducta` (engine + CLI) and `ducta-server` (API + web app).
- Python 3.11–3.14, Spark 3.5 or 4.2 (Python 3.14 needs Spark 4).
- Pre-0.3 compatibility removed (old storage paths, `Ducta_*` variables, old aliases).
- Safer writes: overwrite keeps the Delta schema, 0 rows fails the node, one path per dataset.
- Quality errors fail the node; NULL counts as a violation; `--end-date` includes its day.
- New exit codes: `3` quality, `4` trial or `--node`, `5` connection, `143` interrupted.
- A server outside localhost needs auth, a real `JWT_SECRET_KEY` and admin password.

### Added

- `ducta ai` (draft, fix, review, explain, docs), Architect and Sentinel agents, `ducta skill install`.
- Streaming: Delta merge, quarantine, per-batch quality, auto-restart, `ducta stream plan`,
  live monitor page.
- ML: retrain on drift, promotion policy, `ducta model list | show`.
- `ducta list`, `ducta check`, incremental ingestion, a runs table linked to certificates.

### Fixed

- Interrupted runs are no longer recorded as successful; many stream, quality, ML and UI fixes.

## [0.2.0] - 2026-10-10

Configuration format 2 (`ducta.yaml`, catalog, `pipelines/`); format 1 is no longer read
(`ducta config migrate` converts it).

### Upgrade notes

- Every fingerprint value changes (engine-native fingerprints).
- `-e` is `--env` everywhere; saving from the web app no longer commits.
- Quality reports move to `<paths.output>/<env>/quality/`; contracts use `quality:`.
- MLflow 3.15 or later.

### Added

- Format 2 with TOML/JSON, `defaults`, templates and `ducta config show | explain | diff | convert`.
- Run lock, Delta `merge`, incremental inputs, `evidence_level`, ML scoring and search.

## [0.1.1] - 2026-08-29

Security fixes: CORS and WebSocket `Origin` checks, SQL sanitizer and ingestion hardening.
The CLI exits with meaningful codes; license is Apache-2.0.

## [0.1.0] - 2026-07-22

First public release.

[Unreleased]: https://github.com/faustinolopezramos/ducta/compare/v0.3.1...HEAD
[0.3.1]: https://github.com/faustinolopezramos/ducta/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/faustinolopezramos/ducta/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/faustinolopezramos/ducta/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/faustinolopezramos/ducta/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/faustinolopezramos/ducta/releases/tag/v0.1.0
