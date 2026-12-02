# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Ducta is **alpha**: APIs and configuration can change between minor versions. This file
lists what you need to upgrade and the headlines; the docs explain each feature and
`git log` has the detail.

## [Unreleased]

### Upgrade notes

- Ducta is the engine only: `console`, `core`, `gate`, `setting`, `stream`, `mlrun` and
  `check`. Everything a platform needs on top moved to **ducta-ai**.
- Intents left Ducta: `ducta intent` and `ducta compile` are `ducta-ai intent` and
  `ducta-ai compile`. **`ducta start` no longer refuses stale compiled code in a
  protected environment**; only runs ducta-ai launches are checked. Certificates no
  longer record `compiled_from` (older ones still verify).
- Removed from the public API (now in ducta-ai): the query service and `validate_select`,
  landing of files, tables and storage, dataset location and freshness, human
  certification, engine advice, intent proofs and step descriptions.
- Extras: `query` is now `steps`; `land` is replaced by `ingest` (database ingestion on
  pandas); `ruamel.yaml` is no longer a dependency.
- The `alerts`, `sentinel` and `ai` sections of `ducta.yaml` are kept but no longer read
  by Ducta.
- Errors carry `exit_code`, `error_code` and `retryable`, no HTTP status.
- `ducta.server_secrets` is gone (see `ducta.reserved_env`), as are `state.ai_dir`.

### Added

- Declarative steps: a transform node's `steps:` compiled to SQL and run on Spark or
  pandas/DuckDB (`ducta.compile_stages`, `validate_stages`, `run_stages`).
- `kind: ingest` runs on the pandas engine (PostgreSQL, MySQL/MariaDB, SQL Server).
- Ed25519 certificates (extra `signing`): `DUCTA_CERTIFICATE_PRIVATE_KEY` signs,
  `ducta certify verify --public-key` verifies.
- Cloud metadata addresses are refused, also for JDBC at run time
  (`DUCTA_PRIVATE_NETWORKS=deny` refuses private networks too).
- `ducta.reserved_env` (`DUCTA_RESERVED_ENV`): variables a source may not take
  credentials from.

## [0.4.0] - 2026-11-21

Intent-compiled pipelines, streams wired by catalog name, stricter configuration, a new
palette and logo.

### Upgrade notes

- The AI layer (`ducta ai`, Architect, Sentinel), the web app and its API (`ducta ui`,
  `ducta server`, the `ducta-server` package) moved to a separate package, **ducta-ai**:
  `pip install ducta-ai`, then `ducta-ai …`. The old commands only say so (exit 5).
  The `ai` extra and `ducta.console.launch_ui` are gone; `ducta skill install --agents`
  moved too, and so did `ducta.runs.alerts`, `diagnosis`, `metrics` and `node_tests`
  (now `ducta_ai.runs`).
- Compiling an intent with a model is `ducta-ai compile`; `ducta compile` keeps
  `--stub` and `--verify`. Intents live in `ducta.intent` (was `ducta.ai.intent`).
- `type` is optional and deduced from the nodes; a declared `type` that cannot run its
  nodes is an error.
- Stream nodes write with `stream: {output: <dataset>}`; `outputs:` is an error.
- Stricter configuration: `settings` blocks, `hyperparams.yaml` and quality files reject
  unknown keys and invalid values; `--search` and a ranked `--sweep` need `objective.type`.
- Credential detection moved to `ducta.redaction`.
- The `monitoring` extra is gone (no Ducta code used `prometheus-client`); Ducta no longer
  requires `python-dotenv`, `pydantic-settings` or `typing-extensions`.
- Old quality spellings are errors: `range` takes `min`/`max` (not `min_val`/`max_val`),
  `freshness` takes `column` (not `timestamp_column`), and the run summary is
  `quality.output.global_summary: true` (not `quality.global_summary: {enabled: …}`).

### Added

- Intents: `ducta intent new | status`, `ducta compile [--stub | --verify]`,
  `compiled_from` in certificates (schema 1.12); batch, streaming and ML.
- `py.typed`: type checkers read Ducta's annotations.
- `ducta.profile_dataset` is public and also reports duplicate rows, histograms, date ranges,
  text lengths and anomalies (constant, mostly null, outliers, numbers or dates as text).
- Streams read and write catalog datasets; `lookups` for stream-static joins.
- Quality checks in `quality/pipelines/<pipeline>[/<node>].yaml`.
- `ducta config show --quality | --ml`; `ducta check` warns about wiring and undeclared columns.
- Pandas engine: `settings.engine: pandas` or `engine: pandas` per dataset runs with no JVM
  (csv, json, parquet, excel); extras `local` and `excel`; `ducta.gate.register_reader` /
  `register_writer` (also `ducta.register_reader`) register a format for every pipeline;
  `ducta check` reports a pandas dataset that needs Spark.

### Changed

- New palette and logo; quieter logs (`-v` shows Spark).

### Fixed

- The batch template filtered a pandas frame with Spark's `filter`.
- `file_stream` ignored `input.path`; `compile --verify` locked rules it had not written.
- `ducta check` agrees with `ducta quality validate-config`; web UI fixes.
- Server: retrying a sample run started a full run that wrote the real datasets; a retry now
  repeats the run's sample, nodes, dates, model version and hyperparameters.
- `ducta[all]` on Python 3.11/3.12 could not `import pyarrow` (pyarrow 26 needs NumPy 2): capped below 26 there.
- Docs live at <https://ducta.readthedocs.io>; README and packages link there. macOS `boost` needs `brew install libomp`.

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

[Unreleased]: https://github.com/faustinolopezramos/ducta/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/faustinolopezramos/ducta/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/faustinolopezramos/ducta/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/faustinolopezramos/ducta/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/faustinolopezramos/ducta/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/faustinolopezramos/ducta/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/faustinolopezramos/ducta/releases/tag/v0.1.0
