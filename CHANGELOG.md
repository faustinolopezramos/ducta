# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Ducta is **alpha**: APIs and configuration can change between minor versions. This file
lists what you need to upgrade and the headlines; the docs explain each feature and
`git log` has the detail.

## [Unreleased] - 0.4.0

Ducta becomes the engine only (AI, web app and API move to ducta-server), with a pandas
engine, declarative steps, streams wired by catalog name and stricter configuration.

### Upgrade notes

- `ducta ai`, `ui`, `server`, intents and the platform APIs moved to **ducta-server**; the old commands are gone.
- Extras: `ai` and `monitoring` removed, `query` → `steps`, `land` → `ingest`.
- Python 3.15 supported with pandas 3; a node calling `spark.createDataFrame` on pandas must turn missing text into `None`.
- Configuration: unknown keys and invalid values are errors; `type` is deduced; stream nodes use `stream: {output: …}`; `--search`/ranked `--sweep` need `objective.type`.
- Old quality spellings are errors (`range` → `min`/`max`, `freshness` → `column`, `quality.output.global_summary`).
- `${...}` refused in steps, queries, rules and filters; `${NAME}` refuses login variables (`*_URL`, `*_DSN`…); queries refuse `secret()`.
- Exit codes: Ctrl+C `130`; stream stop `0`/`143`, `4` with a failed node, `7` if already running; bad `--env` `3`; stream on batch pipeline `2`.
- `ducta stream stop` removed (stop with Ctrl+C/SIGTERM); `stream status` reads the journal and gains `-p`/`--limit`.
- A stream node that fails for good now stops the whole stream (exit 4) while `settings.fail_on_error` is true (default).
- A stream stopped after a node failed for good ends `partial_failure` (was `stopped`); a `--mode sync` stream stopped with Ctrl+C/SIGTERM is certified `success` with its nodes (was `failed`, no node).
- Templates no longer set `spark.sql.execution.arrow.pyspark.enabled: false` (add it on PySpark 3.5 + JDK 21).
- `ducta.yaml`: `alerts`, `sentinel`, `ai` and `governance.protected_environments` move under `server:` (an error says where); certificates are schema 1.12 (older ones still verify).
- A platform running a project resolves its relative paths from the project root, as the CLI does (no more `<project>/<env>/` folder).
- `ducta template` removed: `ducta init project --type batch|ml|ml-scoring|streaming|hybrid` writes the same projects.
- `ducta start --node` no longer runs the pipelines before it: it runs that node only and reads their outputs as they are.
- Dependencies: a pipeline whose stream `lookups` read another pipeline's tables now runs it first; pipelines waiting for each other through data are an error at load.
- Python API: `ducta.redaction` replaces `ducta.server_secrets`; `state.ai_dir` and several unused methods removed; errors carry `exit_code`, `error_code`, `retryable`.
- Python API: `compare_environments`, `detect_workspace`, `normalize_workspace_path`, `ed25519_sign`, `ed25519_verify`, `is_pem` removed (now ducta-server's, or `sign_digest`/`verify_digest`).
- Spark: local sessions get Kafka/Delta connectors for the installed PySpark and merge `spark.jars.packages`; drop pinned `_2.12` coordinates for Spark 4.
- Spark: `spark_config` sets `spark.sql.shuffle.partitions`; local sessions disable variable substitution; YAML aliases over 100,000 values are refused.
- Streams: Kafka `parse_json` quarantines malformed messages (`on_malformed: keep` for the old behaviour) and keeps `key`; `file_stream` needs `schema`; file sinks with stale `_spark_metadata` or checkpoints are refused (`ducta stream reset`).
- Quality results change: `anomaly_detection` (robust z-score), `drift_detection` (numeric PSI), `incremental_volume` (median of 30 runs), baseline renewed after 30 days; stricter `stratified`, `range`, `prediction_contract`, `in_memory_handoff`.
- Quality export moves to `<output>/<env>/quality/_export/`; `QualityReportSerializer` and `GateResultSerializer` removed.
- ML: one registry per environment for new projects; `train_with_search` metrics renamed `test_*`/`val_*`; an unchanged retrain is not registered; conflicting `mlops` settings are an error.

### Added

- Pandas engine (csv, json, parquet, excel, no JVM) and `kind: ingest` from PostgreSQL, MySQL, SQL Server.
- Declarative `steps:` on Spark or pandas/DuckDB.
- Streams read/write catalog datasets, `lookups`, `ducta stream reset`, `merge.dedupe_order_by`, Kafka `schema` parsing.
- Quality: `accepted_values`, per-pipeline quality files, new anomaly/drift options, `ducta config show --quality | --ml`.
- ML: single `settings.mlops` block, validation-split scoring, scores in `model list`, `experiment compare --last N`, `load_model`, `read_dataset`.
- Ed25519-signed certificates (`certify verify --require-signature`).
- Stable public API listed in `tests/public_api.txt`; `py.typed`; weekly Dependabot for `poetry.lock`.
- Public API for platforms: `absolute_paths`, `dataset_location`, `function_source_hash`, `resolve_node_dependencies`, `resolved_tree`, `canonical_hash`, `sign_digest`, `verify_digest`.
- Static preflight (`validate_pipeline(static=True)`) checks node functions from their file, never importing them.
- `ducta config graph`: what waits for what and why (declared or deduced), and what `ducta start` runs; `project_graph`, `node_reads` and `node_writes` in the API.
- `ducta start --only` runs a pipeline without the ones it depends on; `--dry-run` shows the chain and what it reuses; a skipped node names who writes its missing input.
- `ducta check` notes `after`/`depends_on` the data already implies or does not back, and streams joined only by a path (`dependency_notes`).
- Cloud metadata addresses refused for every connection; `ducta check` warns about broken Spark/Delta installs.
- `ducta check` warns about a local source file that is not there and a Spark project without PySpark; `ducta start` then stops before running anything.
- New projects: streaming and hybrid templates use catalog names (no `after`, no `checkpoint_location`); every template sets `spark.sql.ansi.enabled` and `metadata.owner`, so `check` is clean.
- Quieter terminal: folder creation, `[node_status]` lines, MLOps duplicates and known Spark 4.2 warnings go to the log file only; a skip names the missing file.
- `ducta stream …` accepts `--base-path` like every other command, and imports the project's transforms from outside its folder.
- Stream nodes take `run: module:function` + `stream.params` (nothing to register); the templates use it.
- `ducta check` includes what `stream plan` checks; `certify show` lists the models a run scored with or registered.
- `quality report --dataset` takes a dataset or node name and searches every pipeline.
- `--search`/`--sweep`: trials 2+ rerun only the training nodes and after; the promote hint appears only when the winner beats Production.
- `ducta start` on a serving pipeline whose model is missing stops before Spark (exit 2) and names the training pipeline.

### Fixed

- Pandas 3 sent missing text to Spark as `"nan"`.
- A blocked quality gate printed no table and did not name the failed check.
- Stream closing summary under-counted batches of short (`available_now`) queries.
- A pipeline's source contract ran twice (preflight and node); `quality report` created empty folders when reading.
- `settings.streaming_transform_modules` was ignored by `ducta stream run` (only `stream plan` used it).
- `sign_certificate_file` signed with HMAC over an Ed25519 key's PEM: such certificates failed `--public-key`.
- A stream reading another stream's dataset by name needed `after` to start after it.
- Chains stop before writing when a pipeline is missing its dates.
- Streams: unrelated pipelines locked each other; failed streams reported success; hybrid pipelines lost checkpoints.
- Quality: `range` compared numbers as text on pandas; missing columns passed; validation on Spark ~2× faster.
- ML: two `Production` versions possible; `model gc` could delete a pinned version; `settings.mlops.gc` refused.
- Config: `format: query` never ran; `on:` read as `true`; steps failed on Spark Connect.
- Security: SQL in a project could read the process environment (signing key included).
- CLI: errors show file and line; `-v`/`-q` after any command; "Did you mean" restored on Python 3.12.16.
- Install: `ducta[all]` on Python 3.11/3.12, PostgreSQL driver in `ingest`, macOS OpenMP notes.
- `run_summary` wrote `model_version` as a decimal (`1.0`) when any run had no model.
- `certify list` showed no quality for stream runs: it counts their checked batches.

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
