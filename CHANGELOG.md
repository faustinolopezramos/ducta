# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Ducta is **alpha**: APIs and configuration can change between minor versions. This file
lists what you need to upgrade and the headlines; the docs explain each feature and
`git log` has the detail.

## [0.4.0] - 2026-12-21

Ducta becomes the engine only (AI, web app and API move to ducta-server), with a pandas
engine, declarative steps, streams wired by catalog name and stricter configuration.

### Upgrade notes

- **Packages:** `ducta ai`, `ui`, `server` and the platform APIs moved to `ducta-server`. Extras: `ai` and `monitoring` removed, `query` → `steps`, `land` → `ingest`; `boost` and `all` no longer install LightGBM (CVE-2026-92786, no fix yet): `pip install lightgbm` if you use it.
- **Commands:** `ducta template` → `ducta init project --type …`; `ducta stream stop` → Ctrl+C or SIGTERM; `start --node` runs only that node.
- **Exit codes:** Ctrl+C `130`, bad `--env` `3`, stream on a batch pipeline `2`; streams: stopped `0`/`143`, failed node `4`, already running `7`.
- **Configuration:** unknown keys, invalid values and pipelines that wait for each other are errors; `alerts`, `sentinel`, `ai` and `governance.protected_environments` move under `server:`.
- **Variables:** `${...}` is refused in steps, queries, rules and filters; `${NAME}` refuses login variables (`*_URL`, `*_DSN`…); queries refuse `secret()`.
- **Spark:** local sessions add the Kafka/Delta connectors (drop pinned `_2.12` coordinates on Spark 4) and disable variable substitution; new projects need Arrow turned off by hand on PySpark 3.5 + JDK 21.
- **Pandas 3:** turn missing text into `None` before `spark.createDataFrame`.
- **Streams:** nodes use `stream: {output: …}`; a node that fails for good stops the stream; Kafka `parse_json` quarantines malformed messages; `file_stream` needs `schema`; stale file sinks need `ducta stream reset`.
- **Quality:** old spellings are errors (`range` → `min`/`max`, `freshness` → `column`, `quality.output.global_summary`); anomaly, drift and volume results change; several checks are stricter; exports move to `<output>/<env>/quality/_export/`.
- **ML:** `--search` and ranked `--sweep` need `objective.type`; conflicting `mlops` settings are an error; search metrics are named `test_*`/`val_*`; new projects have one registry per environment; an unchanged retrain is not registered.
- **Python API:** `ducta.redaction` replaces `ducta.server_secrets`; `sign_digest`/`verify_digest` replace `ed25519_sign`/`ed25519_verify`; removed `compare_environments`, `detect_workspace`, `normalize_workspace_path`, `is_pem`, `state.ai_dir`, `QualityReportSerializer`, `GateResultSerializer`.
- **Platforms:** a project's relative paths resolve from its root (no more `<project>/<env>/` folder). Certificates are schema 1.12; older ones still verify.

### Added

- Pandas engine (no JVM), ingestion from PostgreSQL, MySQL and SQL Server, declarative `steps:`, Python 3.15.
- Streams: catalog datasets, `lookups`, `run: module:function`, `merge.dedupe_order_by`, `ducta stream reset`.
- CLI: `ducta config graph`, `ducta start --only`, more problems found by `ducta check`, quieter terminal.
- Quality and ML: `accepted_values`, per-pipeline quality files, single `settings.mlops` block, `load_model`, faster `--search`.
- Ed25519-signed certificates and a stable, typed public API.

### Fixed

- Pandas 3 sent missing text to Spark as `"nan"`.
- Streams: failed streams reported success and hybrid pipelines lost checkpoints.
- Quality: missing columns passed; `range` compared numbers as text on pandas.
- ML: two `Production` versions were possible; `model gc` could delete a pinned version.
- Config: `format: query` never ran; `on:` was read as `true`; steps failed on Spark Connect.
- Install: `ducta[all]` on Python 3.11 and 3.12.

### Security

- SQL in a project could read the process environment, signing key included.
- Connections to cloud metadata addresses are refused.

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
