<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/faustinolopezramos/ducta/main/docs/img/ducta-logo-dark.svg">
  <img src="https://raw.githubusercontent.com/faustinolopezramos/ducta/main/docs/img/ducta-logo.svg" alt="Ducta logo: two streams merging into one conduit" width="120" height="120">
</picture>

# DUCTA

### Build data pipelines you can trust.

An open-source Python framework for building **reproducible**, **quality-controlled**
and **auditable** data pipelines across local Spark and Databricks.

[![Python](https://img.shields.io/badge/python-3.11%20|%203.12%20|%203.13%20|%203.14-blue)](https://www.python.org/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](https://github.com/faustinolopezramos/ducta/blob/main/LICENSE)
[![Status: Alpha](https://img.shields.io/badge/status-alpha-orange)](https://github.com/faustinolopezramos/ducta/blob/main/CHANGELOG.md)
[![PyPI](https://img.shields.io/pypi/v/ducta)](https://pypi.org/project/ducta/)
[![Docs](https://readthedocs.org/projects/ducta/badge/?version=stable)](https://ducta.readthedocs.io/en/stable/)
[![CI](https://github.com/faustinolopezramos/ducta/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/faustinolopezramos/ducta/actions/workflows/ci.yml)

**[Documentation](https://ducta.readthedocs.io/en/stable/)** · [Changelog](https://github.com/faustinolopezramos/ducta/blob/main/CHANGELOG.md) · [Security](https://github.com/faustinolopezramos/ducta/blob/main/SECURITY.md)

</div>

---

## Quick Start

**Requires Python 3.11–3.14 and a JDK 17 or 21** (Spark runs on it). From nothing
to a verified run in under five minutes:

<!--
  TODO — the demo asset does not exist yet. Record the three commands below as
  docs/img/ducta-demo.gif, commit it, then delete these comment markers to show it.
  The URL must stay absolute: this README is also the PyPI long description,
  where relative image paths do not resolve.

<div align="center">
  <img src="https://raw.githubusercontent.com/faustinolopezramos/ducta/main/docs/img/ducta-demo.gif"
       alt="Scaffold a project, run a pipeline, verify its certificate — in 60 seconds"
       width="760">
</div>
-->

```bash
pip install "ducta[spark]"

# A project in the Medallion layout (bronze → silver → gold), with sample data
ducta init project --name my_project && cd my_project

# Run the pipeline it ships with
ducta start --env dev --pipeline etl
```

The project ships **sample data and a working `etl` pipeline** (Extract → Transform →
Load, CSV → Parquet → CSV), so the run reads real rows, applies quality checks,
writes output and emits a run certificate before you have written a line of code.
The log ends like this:

```text
⚙ EXECUTION SUMMARY  •  3 nodes

  ✓  extract    0.69s  bronze.etl.raw_data  508 rows
  ✓  transform  1.16s  silver.etl.clean_data  478 rows
  ✓  load       0.48s  gold.etl.final_output  5 rows

Ducta: [14:07:36] INFO     Run Certificate written:
data/dev/.ducta/runs/8cae884098df48d1a88a81308ffd5c11/certificate.json
(run_id=8cae884098df48d1a88a81308ffd5c11, status=success)
Ducta: [14:07:36] INFO       verify it: ducta certify verify --run-id 8cae884098df48d1a88a81308ffd5c11

✓ EXECUTION COMPLETED  •  Pipeline: etl
```

Run the `verify it` line to prove what just happened (the first characters of the
run id are enough):

```bash
ducta certify verify --run-id 8cae8840     # integrity OK: the certificate matches what ran
ducta certify list                         # every run recorded here
ducta check -e dev                         # check the project without running it (no Spark)
```

> **Budget about 4 minutes, and it is nearly all `pip`.** Ducta itself is small;
> `pyspark` is a ~300 MB download. Once installed, scaffolding is instant and the
> sample pipeline runs in seconds. If Java or PySpark are the wrong versions for
> each other, `ducta check` says so and how to fix it.

<details>
<summary><b>Do I really need Spark?</b> — and other extras</summary>

**To *execute* a pipeline, yes.** Every file reader and writer is Spark-backed
(`ducta.gate`), so a run that touches data needs a session.

**To install, scaffold, or inspect one, no.** The session is created lazily on
first genuine access, so on a bare `pip install ducta` these all work:
`ducta init project`, `ducta config list-pipelines`, `ducta check`,
and `ducta certify list/show/verify`. Useful in CI, where you may want to
validate configuration or check certificates without paying for a JVM.

```bash
pip install "ducta[mlops]"        # + experiment tracking & model registry
pip install "ducta[ai]"           # + drafting, fixing and reviewing pipelines with a model
pip install "ducta[delta]"        # + Delta Lake (time travel, MERGE, streaming upserts)
pip install "ducta[all]"          # everything above
```

**The web app is a package of its own.** `pip install ducta-server` adds the web app
and its REST API (and installs `ducta` with it, at the same version). Install only
`ducta` to work from the command line, only `ducta-server` to work from the browser,
or both.

**`databricks` is a separate, mutually exclusive extra.** Use
`pip install "ducta[databricks]"` *instead of* `[spark]`, never alongside it:
`databricks-connect` ships its own `pyspark` package and overwrites the real
one, after which local execution fails. That is why it is not part of `[all]`.
You do not need to think about this until you actually target Databricks.

</details>

---

## Why Ducta?

<table>
<tr>
<td width="33%" valign="top">

### BUILD

Define pipelines with configuration and ordinary Python.

Your transformations are plain functions taking DataFrames. Ducta resolves the
dependency graph, runs the nodes in the right order, and handles the I/O — the
same project runs on local Spark or Databricks with no code change.

</td>
<td width="33%" valign="top">

### QUALITY

Validate data automatically before bad data moves downstream.

Declare checks next to the step that produces the data — row counts, null
rates, ranges, duplicates, schema, freshness, drift. A quality gate decides
whether a failure warns or halts the run.

</td>
<td width="33%" valign="top">

### PROVE

Every execution produces verifiable evidence of what ran, against which data,
and with what result.

Each run emits a self-hashed **run certificate**: inputs and outputs
fingerprinted, every node's outcome, every quality verdict — integrity-checked,
and tamper-evident once you configure a signing key.

</td>
</tr>
</table>

---

## Add a pipeline of your own

Inside the project you just created.

### 1. Write the transformation

A normal Python function. Ducta passes the input DataFrame and the run's date
range; you return the result.

```python
# pipelines/sales.py
def clean_sales(sales, start_date, end_date):
    return sales.dropna()
```

### 2. Declare the data

Every dataset is declared once, in `catalog/`. Put your file at `data/sales.csv`
(the checks below expect an `id` column and at least 1,000 rows) and add it to
the sources:

```yaml
# catalog/sources.yaml — add at the end
raw_sales:
  format: csv
  path: data/sales.csv
  options: {header: true, inferSchema: true}
```

```yaml
# catalog/silver.yaml — add at the end
silver.sales.clean_sales:
  description: Sales with no missing values
  format: parquet
```

With no `path`, a dotted name is stored by its parts: `data/<env>/silver/sales/clean_sales`.

### 3. Wire it up

```yaml
# pipelines/sales_daily.yaml — the pipeline (file name) and its nodes
nodes:
  clean_sales:
    run: pipelines.sales:clean_sales
    inputs: {sales: raw_sales}
    outputs: [silver.sales.clean_sales]
    quality:
      checks:
        row_count: {min: 1000}                      # expect at least 1,000 rows
        null_rate: {columns: [id], threshold: 0.0}  # no missing ids
        duplicates: {columns: [id]}                 # ids must be unique
      gate: {max_errors: 0}                         # any error blocks downstream steps
```

A misspelled key or a dataset name missing from the catalog is reported with
its file and line; a wrong check parameter (`thresold`) is caught by the
preflight — either way, before anything runs.

### 4. Run it

```bash
ducta start --env dev --pipeline sales_daily \
  --start-date 2026-01-01 --end-date 2026-01-31
```

Ducta reads `raw_sales`, runs `clean_sales`, validates the output, writes
`silver.sales.clean_sales`, and records a run certificate — all from that
configuration. Ducta accepts more than most projects need: the
[recommended path](https://ducta.readthedocs.io/en/stable/configuration.html#recommended-path)
says what to use first and what to leave for later.

### YAML, TOML or JSON

The format is only syntax: `ducta.*`, the catalog and each file under `pipelines/`
can be YAML, TOML or JSON, and a project may mix them. All three mean the same
thing — `ducta config show --engine` prints identical documents for them.

```bash
ducta init project --name orders --format toml           # start in another format
ducta config convert --to json --out ../orders-json      # rewrite a project in another one
```

YAML keeps comments, TOML suits flat settings, JSON suits files written by tools;
`ducta check` reports errors with file and line in all three. Examples in each:
[File formats](https://ducta.readthedocs.io/en/stable/configuration.html#file-formats).

### Prefer a visual workspace?

```bash
pip install ducta-server           # the web app (same version as ducta)
ducta-server --port 8000           # web app & API docs at http://localhost:8000
```

Browse pipelines, edit configuration, launch runs, and watch logs stream live.

### Working with an AI coding assistant?

```bash
ducta skill install        # Claude Code, Codex, Gemini CLI, GitHub Copilot…
```

Ducta ships an [Agent Skill](https://agentskills.io) that teaches your assistant to set
up, validate, run and debug Ducta projects with you. Details:
[AI Assistants](https://ducta.readthedocs.io/en/stable/ai_assistants.html).

---

## See it in action

**What you declared** — a catalog entry, a pipeline file and one Python function:

```mermaid
flowchart LR
    A["raw_sales<br/><i>csv</i>"] --> B["clean_sales<br/><i>pipelines.sales:clean_sales</i>"]
    B --> C{"quality gate<br/>row_count · null_rate · duplicates"}
    C -->|pass| D["silver.sales.clean_sales<br/><i>parquet</i>"]
    C -->|fail| E["run halted<br/>downstream skipped"]
```

**What Ducta produced** — `<output>/<env>/.ducta/runs/<run-id>/certificate.json`:

```jsonc
{
  "schema_version": "1.12",
  "run_id": "9f3c1a70b4d84e2ba61c07d5e8f21c3d",
  "pipeline": "sales_daily",
  "environment_name": "dev",
  "status": "success",
  "started_at": "2026-01-01T09:00:00+00:00",
  "ended_at": "2026-01-01T09:01:12+00:00",
  "duration_seconds": 72.418,
  "ducta_version": "0.4.0",
  "config_fingerprint": "sha256:6c1f…",     // the config this ran with
  "environment": {                           // where it ran
    "python_version": "3.12.4", "os_info": "Linux 6.8.0",
    "git_commit": "b7f0e91", "git_branch": "main", "git_dirty": false,
    "pip_packages": { … }, "env_hash": "sha256:0d5a…"
  },
  "nodes": [
    { "name": "clean_sales", "type": "batch", "status": "success",
      "duration_seconds": 41.09, "ended_at": "2026-01-01T09:01:10+00:00",
      "outputs": ["silver.sales.clean_sales"], "error": null }
  ],
  "inputs": {                                // which data went in
    "raw_sales": { "filepath": "data/sales.csv", "file_size_bytes": 48213904,
                   "engine": "spark", "algorithm": "xxhash64-multiset/v3",
                   "mode": "exact", "row_count": 1204331,
                   "schema_hash": "sha256:9ab0…",
                   "content_hash": "sha256:31de…",
                   "fingerprint": "sha256:31de…" }
  },
  "outputs": {                               // which data came out
    "silver.sales.clean_sales": { "engine": "spark",
                                  "algorithm": "xxhash64-multiset/v3",
                                  "mode": "exact", "row_count": 1198677,
                                  "content_hash": "sha256:7c42…",
                                  "fingerprint": "sha256:7c42…" }
  },
  "quality": [                               // every verdict, not just failures
    { "node": "clean_sales", "phase": "data_quality", "passed": true,
      "score": 1.0, "errors": 0, "warnings": 0, "checks": 3 }
  ],
  "code": { "nodes": { "pipelines.sales.clean_sales": {   // the logic each node ran
    "scope": "function", "source_hash": "sha256:52aa…" } } },
  "error": null,                             // the run's error, when it failed
  "evidence_complete": true,                 // did the run record everything it was asked to?
  "evidence_gaps": [],                       // and if not, what it could not record
  "signed": true,                            // inside the hash, so it cannot be stripped
  "evidence_level": "signed",                // the project's evidence policy, also hashed
  "certificate_hash": "sha256:e1b7…",        // SHA-256 over everything above
  "signature": "hmac-sha256:44c9…",          // optional, when a key is configured
  "key_id": "3f9a1c…"                        // which key signed it
}
```

An ML run also records `mlops_run_id`, its tracked run; a stream node's entry
carries its batches and its rows read, written and quarantined.

**Verify it later** — anyone, on any machine, without rerunning the pipeline:

```bash
ducta certify list                                    # every run recorded here
ducta certify show   --run-id 9f3c1a70               # a prefix is enough
ducta certify verify --run-id 9f3c1a70               # integrity (+ signature, with the key)
ducta certify verify --run-id 9f3c1a70 --reproduce \
  --start-date 2026-01-01 --end-date 2026-01-31       # re-run, compare every output
```

**What a certificate proves depends on what you give it:**

| `verify` reports | What it proves | What it needs |
|---|---|---|
| `integrity` | The file was not corrupted or edited by accident since the run wrote it. | Nothing: `certificate_hash` is always there. |
| `authenticated` | It was produced by whoever holds the key, and nobody changed it since: tamper-evident. | `DUCTA_CERTIFICATE_KEY` set when the run happens. |
| `--reproduce` | Running the pipeline again today produces the same outputs. | The pipeline and its inputs, still available. |

The hash alone is no defence against someone who edits the file on purpose: they
can recompute it. **Configure a key for any certificate you will rely on as
evidence later.** Details, and the mistakes to avoid:
[Run Certificates](https://ducta.readthedocs.io/en/stable/tutorials/certificates.html).

**Choose how much evidence a run must leave.** `evidence_level` in
`global_config` is the project's policy, not Ducta's:

| `evidence_level` | Certificate | If it cannot be written | Signing key |
|---|---|---|---|
| `off` | none | — | — |
| `record` *(default)* | written | warning, run still succeeds | optional |
| `required` | written | the run fails | optional |
| `signed` | written and signed | the run fails | required — preflight fails without it |

`ducta template --evidence-level signed …` writes the choice into a new
project. The level is recorded inside the certificate, so a `signed`
certificate is held to it later: verifying one without the key reports
integrity only and exits non-zero until the signature is checked.

---

## Why not X?

Ducta is not trying to replace your scheduler or your warehouse. It occupies
the space between them: **the execution of one pipeline, and the evidence that
it ran correctly.** An honest comparison:

| Instead of Ducta, use… | …when | Ducta's difference |
|---|---|---|
| **Airflow / Dagster / Prefect** | You need scheduling, backfills across many pipelines, a multi-team DAG estate. | Ducta has **no scheduler** and does not want one. It is the thing your Airflow task *calls* — see the [Airflow tutorial](https://ducta.readthedocs.io/en/stable/tutorials/airflow_integration.html). It does retry nodes and send alerts (failures, quality gates, slow runs, missed SLAs, stream incidents) for the runs it executes. Dagster overlaps most (assets, checks); it is far more mature and far larger. |
| **dbt** | Your transformations are SQL inside a warehouse. | dbt is excellent and Ducta does not compete with it in-warehouse. Ducta is for Spark/Python work — non-SQL transforms, ML steps, streaming — where dbt does not reach. |
| **Great Expectations / Soda / Pandera** | You want data quality as a standalone, deeply featured product with its own docs and catalog. | Ducta's checks are simpler and fewer, but they live *inside* execution: a gate can stop a run mid-DAG, and the results land in the run certificate automatically rather than in a separate report. |
| **MLflow / Weights & Biases** | Experiment tracking is your primary need. | Ducta's `mlrun` is self-contained tracking + a model registry wired to pipeline runs, with an optional MLflow bridge. If you already run MLflow, use the bridge rather than switching. |
| **Plain PySpark + a repo of scripts** | The pipeline is small, one person owns it, and nobody will ever ask what ran last Tuesday. | Ducta's cost is configuration; the return is dependency resolution, enforced quality, and an audit trail you get without writing it. Below a certain size that trade is not worth it. |
| **Nothing yet — you are evaluating** | You need production stability today. | **Ducta is alpha** (the PyPI badge above shows the current release). APIs and configuration can change between releases. Read the [CHANGELOG](https://github.com/faustinolopezramos/ducta/blob/main/CHANGELOG.md) before depending on it. |

**Where Ducta is genuinely different:** the run certificate. Most tools can
tell you a job succeeded. Ducta gives you a portable, self-hashed and
signable file attesting *which config, which data went in, which data came
out, and which quality verdicts* — verifiable months later by someone who was
not there.

Each dataset's fingerprint is an **order-independent digest of its rows**: a
changed cell changes it, a re-export that only reorders rows does not. By default
(`fingerprint_mode: auto`) the cost follows what the run processed — every row of
a small dataset or of the run's window, a Delta table by its commit version, a
sample above 10 GiB — and the certificate records the mode it actually used.
`exact`, `exact_crypto` (SHA-256 per row, for when the evidence must survive an
adversary), `sample` and `schema` are the other choices:
[Fingerprint modes](https://ducta.readthedocs.io/en/stable/tutorials/certificates.html).

---

## Architecture

Ducta is a layered set of modules; each has its own README with a deeper tour.

```mermaid
flowchart TD
    subgraph Interfaces
        CLI["<b>console</b><br/>the ducta CLI"]
        API["<b>ducta-server</b><br/>FastAPI REST + WebSocket<br/>(separate package)"]
        UI["<b>web app</b><br/>React, served by ducta-server"]
    end

    subgraph Engine
        CORE["<b>core</b><br/>DAG resolution · parallel execution<br/>run certificates"]
    end

    subgraph Capabilities
        CHECK["<b>check</b><br/>quality checks & gates"]
        STREAM["<b>stream</b><br/>Structured Streaming"]
        MLRUN["<b>mlrun</b><br/>tracking · registry · fingerprints"]
        GATE["<b>gate</b><br/>I/O: Spark · JDBC"]
    end

    AI["<b>ai</b><br/>draft · fix · review · Architect · Sentinel"]

    SET["<b>setting</b><br/>YAML/TOML/JSON → typed Context"]

    UI --> API
    CLI --> CORE
    API --> CORE
    CLI & API --> AI
    AI --> SET
    CORE --> CHECK & STREAM & MLRUN & GATE
    CHECK & STREAM & MLRUN & GATE --> SET
    CORE --> SET
```

| Module | Responsibility | Deeper tour |
|---|---|---|
| [`setting`](https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/setting/README.md) | Loads, interpolates and validates every config source into one typed, environment-aware `Context`. | Foundation |
| [`gate`](https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/gate/README.md) | Secure read/write: Spark for every file format and table (pandas for pickle datasets), plus a sanitized JDBC gateway. | Physical I/O |
| [`check`](https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/check/README.md) | Engine-agnostic checks before and after each node; quality gates that block, warn or skip. | Data quality |
| [`mlrun`](https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/mlrun/README.md) | Experiment tracking, versioned model registry with a promotion policy, retraining on drift, data fingerprinting, hyperparameter search, reproducible splits. | MLOps |
| [`stream`](https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/stream/README.md) | Declarative Spark Structured Streaming: readers, sinks, checkpoints, query supervision; per-batch merge, quarantine and quality checks, a run journal and live alerts. | Streaming |
| [`core`](https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/core/README.md) | Turns a `Context` into running work — dependency graph, parallel nodes, gates, run certificate. | Execution engine |
| [`console`](https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/console/README.md) | The `ducta` executable: run, scaffold, inspect, verify. | CLI |
| [`ducta_server`](https://github.com/faustinolopezramos/ducta/blob/main/server/src/ducta_server/README.md) | REST + WebSocket over the engine; serves the bundled web app. A separate package, `ducta-server`. | Service |
| [`ai`](https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/ai/README.md) | A local or remote model drafts, fixes, reviews and explains pipelines (`ducta ai`); every draft is validated, and nothing is written until a person accepts it. Also ships the agent skill (`ducta skill`). | Authoring assistance |
| `runs` | What a finished run leaves behind and how to read it: run records, certificates, the run table, failure diagnosis (what failed, where, what changed), alerts. Shared by the CLI, `ducta ai` and the server. | Run evidence |
| `project_store` | Reads and writes a project's `ducta.yaml`, `catalog.yaml` and `pipelines/` in place (comments kept), validates every edit, and checks drafts. Shared by `ducta ai` and the server. | Project files |
| `skills` | The agent skill (`ducta skill install`): Ducta's reference for Claude Code and other agents. | Agent skill |

### The public API

Everything Ducta promises not to move without a deprecation is re-exported from
the top-level package:

```python
import ducta

ducta.PipelineExecutor, ducta.Context
ducta.RunCertificate, ducta.verify_certificate, ducta.load_certificate, ducta.build_certificate
ducta.register_check, ducta.CheckResult, ducta.QualityReport   # data quality
ducta.ReaderFactory, ducta.WriterFactory                       # I/O extension points
ducta.DuctaError                                               # base of every Ducta exception
```

`dir(ducta)` lists the full set. Anything reached through a deeper path —
`ducta.core.executors.batch`, `ducta.check.engine` — is internal and may move
between releases. These names resolve lazily, so `import ducta` costs nothing
and stays usable on a bare `pip install ducta` with no Spark present.

**Two design decisions worth knowing:**

- **Configuration is data, not code.** Everything the engine needs arrives as a
  validated `Context`. That is what makes the same project run unchanged on a
  laptop and on Databricks — and what makes `config_fingerprint` meaningful.
- **Evidence is collected during execution, not reconstructed after.** A
  thread-safe `RunLedger` accumulates node outcomes, quality verdicts and I/O
  fingerprints as the run happens, and the certificate is sealed from it.

---

## Roadmap

Direction, not commitments — Ducta is alpha and priorities move. The
[CHANGELOG](https://github.com/faustinolopezramos/ducta/blob/main/CHANGELOG.md) is the record of what actually shipped.

**Shipped in `0.4.0`** (see the CHANGELOG)

- Intent-compiled pipelines: describe what a pipeline must do (`ducta intent new`),
  `ducta compile` writes it, and the run certificate records the intent it came from.
- Streams read and write catalog datasets by name, and join static tables through
  `lookups`.
- Stricter configuration: `settings` blocks, `hyperparams.yaml` and quality files
  reject unknown keys and invalid values instead of ignoring them.

**Shipped in `0.3.0`**

- Streams with the guarantees of a batch run: per-batch MERGE into Delta,
  quarantine of the rows a rule rejects (or of a batch the quality gate blocks),
  the node's quality checks on every batch, a run journal that outlives the
  process, a certificate for every streaming run, and alerts while it runs.
- A model reaches production only through the project's promotion policy (from the
  training node, the CLI or the web app, every decision audit-logged), a scoring
  pipeline's `retrain:` runs the training when its drift checks fail, and the ML
  templates ship a CI workflow that trains through that gate.

**Next**

- Showing a stream node's quarantine and gate verdicts in the web app (it shows the
  plan and the live counters today, not the verdicts).
- **`pip install ducta && ducta demo`** — a zero-configuration first run with no
  Spark and no scaffolding, printing each stage as it happens and ending at a
  certificate path. The blocker is narrow and known: `pandas` is already a core
  dependency, the quality engine is already engine-agnostic, and certificates
  already write without a session — but every file reader and writer in
  `ducta.gate` is Spark-backed, so a pipeline cannot read a CSV without a JVM.
  A pandas-backed reader/writer family, registered through the existing
  `register_reader` / `register_writer` hooks, is what stands between today and
  a sub-30-second first run.
- Declaring the configuration schema and the public Python API stable — the
  gate to leaving alpha.
- Broader Databricks coverage: Unity Catalog paths exercised end to end.
- Certificate ergonomics: verifying a whole directory of certificates in CI
  (comparing two runs is `ducta certify diff`).
- Stream-stream joins: several streaming inputs per node, with watermarks
  (stream-static joins shipped in `0.4.0` as `lookups`).

**Exploring**

- A published catalog of run certificates, so evidence is queryable across runs
  rather than one file at a time.
- More quality checks contributed as plugins via `register_check`.

Have an opinion on the order? [Open an issue](https://github.com/faustinolopezramos/ducta/issues).

---

## Contributing

**Using Ducta and contributing to it are different paths.** To *use* it,
`pip install ducta` — you never touch this source tree. **This repository is
organized for contributors** working on Ducta itself, and its layout and
tooling reflect that.

If you are working from source, do not use `pip` — set up the dev environment
with Poetry (or Docker). [CONTRIBUTING.md](https://github.com/faustinolopezramos/ducta/blob/main/CONTRIBUTING.md) has the full setup,
the test workflow, and the conventions.

Good first contributions: a new quality check via `register_check`, a project
template, or a docs tutorial. Issues and pull requests are welcome.

---

## License

[Apache License 2.0](https://github.com/faustinolopezramos/ducta/blob/main/LICENSE). Copyright © Faustino Lopez Ramos.
