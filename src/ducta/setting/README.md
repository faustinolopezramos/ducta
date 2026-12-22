# Ducta Setting

> **The configuration foundation of Ducta.** It reads a project's `ducta.yaml`, `catalog.yaml` and `pipelines/*.yaml`, applies the active environment, validates everything — reporting every problem with its file and line — and builds the **`Context`** object the rest of the framework consumes.

## At a glance

| | |
|---|---|
| **Purpose** | Load → interpolate → validate → model configuration into a typed `Context` |
| **Layer** | Foundation / Configuration |
| **Depends on** | `check` (check registry and parameters, for validation and the JSON Schema), `gate` (JDBC connections, SQL predicate vetting, path checks); lazily `mlrun` (hyperparameter files) and `core` (`ml_contract`, in `project.inspect`) |
| **Used by** | Every other Ducta module |
| **Key entry points** | `load_project`, `validate_project`, `compile_project`, `Context`, `SparkSessionManager` |
| **Install** | Bundled with the core engine (`pip install ducta`) |

## Where it fits

```mermaid
flowchart TD
    console["console · CLI"] --> core
    setting["setting · Config foundation"] --> core["core · Orchestration"]
    core --> gate["gate · Data I/O"]
    core --> stream["stream · Streaming"]
    core --> check["check · Data quality"]
    core --> mlrun["mlrun · MLOps"]
    style setting fill:#4f46e5,stroke:#312e81,color:#fff
```

---

## 1. Overview

### For Non-Technical Users
Every data pipeline needs to know *what* to run, *where* the data lives, and *how* the environment (development vs. production) differs. Ducta Setting is the **control panel** that reads those settings from simple text files and makes sure they are correct *before* anything runs:
*   **Three small files** describe a project: its settings, its datasets, and its pipelines.
*   **Mistakes are caught before anything runs** — a misspelled key is an error naming the file, the line and the likely intended key, never silently ignored.
*   **Adapts to each environment** — `dev`, `sandbox`, `staging` and `prod` state only what differs from the base project.

### For Technical Users
Ducta Setting is the declarative configuration layer of the framework:
*   **Project model** (`project/schema.py`): strict pydantic models for `ducta.yaml` (`ProjectFile`), `catalog.yaml` (`CatalogEntry`) and `pipelines/<name>.yaml` (`PipelineFile`, with `transform`/`ingest`/`stream` node kinds). Unknown keys are errors with a suggestion; `json_schema()` feeds `ducta config schema` and editor completion.
*   **Loader** (`project/`): `reader.py` reads the files keeping each key's file and line; `overlay.py` applies `environments.<env>` as a deep merge (dotted keys address one value); `validation.py` validates the result and the references between files; `compiler.py` **compiles** it to the five engine documents (`global_config`, `pipelines_config`, `nodes_config`, `input_config`, `output_config`) that `Context` and the engine consume. `loader.py` builds the `Context` from them and re-exports the names the rest of Ducta imports.
*   **File formats** (`project/files.py`): `ducta`, `catalog`, `pipelines/` and `templates/` can be YAML, TOML or JSON, with the line of every key kept for errors (TOML: every `key = value` under its table). One file per role: `ducta.yaml` next to `ducta.toml` is an error.
*   **Split catalog and profiles** (`project/reader.py`'s `read_project`): the catalog is `catalog.*` **or** a `catalog/` folder of per-layer files (any depth; both together, or a dataset declared twice, is an error naming the files). `quality/profiles.*` is merged into `settings.quality.profiles` before environments apply; a profile in both places is an error. A dataset's contract is `quality:` (same name as on a node). `merge_quality_files` folds `quality/pipelines/<pipeline>.*` (node → `{quality, input_checks}`) and `quality/pipelines/<pipeline>/<node>.*` into the nodes after templates expand and before `defaults`, keeping each key's file:line; an unknown pipeline or node, or a block in two places, is an error. `quality_homes` records which file each block came from, so the project store writes changes back there.
*   **Defaults and templates** (`project/defaults.py`): `extends` / `params` build a pipeline on a template (`${params.x}` substitution, no logic), and `defaults` give datasets and nodes the values they do not set. Both run on the raw files, before validation.
*   **Inspection** (`project/inspect.py`): `resolved_tree`, `explain` (a value's file, template, defaults and environment layers, each with file:line), `ml_plan` and `quality_plan` (`config show --ml | --quality`), `diff_trees` and `convert_project` behind `ducta config show | explain | diff | convert`.
*   **Advice** (`project/wiring.py`, `project/quality_advice.py`): warnings about a validated project that loads but probably does not do what was meant — a dataset no node writes, `type: hybrid` with no stream, a check naming a column the dataset's contract does not declare, an `after`/`depends_on` the data already implies or does not back (`dependency_notes`) — shown by `ducta check` (`Wiring:` / `Quality:` / `Dependencies:`) and the web Problems panel.
*   **The dependency graph** (`project/graph.py`): what waits for what, by pipeline — node edges and pipeline edges, each with the datasets behind it and whether it is declared, deduced or `live` (a stream's output, which nothing waits for). `ducta config graph` prints it, `dependency_notes` and the cycle check read it. The engine finds the same edges on the compiled project (`dependency_inference.py`, which reads a stream's named input, sink and lookups); the compiler writes a stream's deduced edges into its `dependencies`, since the stream engine orders queries by them, and decompiling drops them again. Errors stay in `validation.py`, which also checks a stream's named catalog datasets and `lookups`, a declared `type` against the nodes, and that a quality block's profile and the checks its gate requires exist. `ProjectFile` closes each `settings` block (`mlflow`, `run_lock`, `chain`, `quality`, `mlops`, `ingestion`, `format_policy`) to the keys in `SETTINGS_BLOCK_KEYS` — the keys the engine reads, guarded both ways by `tests/setting/test_settings_blocks_are_read.py`.
*   **Decompiling** (`project/decompile.py`): engine documents back to project files, used by the API's project store.
*   **Engine settings schema** (`schemas.py`): `GlobalConfigSchema` declares every setting the engine reads — the keys `settings:` accepts — plus the node/pipeline/dataset models the engine documents are validated against.
*   **Variable interpolation** (`interpolator.py`): `${VAR}` substitution from the process environment, refusing secret-looking names, with circular-reference guards.
*   **Environments** (`environments.py`): the default names (`base`/`dev`/`sandbox`/`staging`/`prod`), aliases (`production` → `prod`, `test` → `sandbox`), `sandbox_<developer>` variants, and the sanitising of a name for use in a path.
*   **Context** (`contexts.py`): the validated engine documents (plain mappings, as `compile_project` produces them) plus the Spark session, pipelines and nodes accessors. A relative path in a project means "from the project root": the CLI runs there, and a process that runs a project from elsewhere (a platform) calls `absolute_paths(context, project_root)` (`project/context.py`), which makes the project paths, the catalog's `path`/`filepath` and a stream node's inline paths absolute.
*   **Spark session lifecycle** (`session.py`): thread-safe, per-config caching with timeout detection, graceful streaming-query shutdown, protected-config guards, and Delta wiring for local sessions.

---

## 2. Configuration

A project is `ducta.yaml` (project, `paths`, `settings`, `environments`),
`catalog.yaml` (every dataset once) and one `pipelines/<name>.yaml` per
pipeline. `docs/configuration.rst` is the full reference.

```yaml
# ducta.yaml
version: 2
project: sales
paths: {input: data/raw, output: data/processed}
settings: {max_parallel_nodes: 4, log_level: INFO}
environments:
  dev: {settings: {max_parallel_nodes: 1, log_level: DEBUG}}
  prod: {settings: {mlops_required: true}}
```

```yaml
# catalog.yaml
raw_sales:
  format: csv
  path: ${paths.input}/sales.csv
  options: {header: true, inferSchema: true}
core.analytics.sales_clean:
  format: parquet
  write: {mode: overwrite}
```

```yaml
# pipelines/sales_daily.yaml
nodes:
  clean_sales:
    run: myproject.nodes:clean_sales
    inputs: {raw: raw_sales}
    outputs: [core.analytics.sales_clean]
```

### What the loader produces

| Engine document | From |
|---|---|
| `global_config` | `settings`, plus `project_name`, `input_path`/`output_path` from `paths` |
| `pipelines_config` | each pipeline file's keys, with `nodes` as the list of its node names |
| `nodes_config` | each node: `run` → `module`/`function`, `inputs`/`outputs` → `input`/`output`, `after` → `dependencies`, `quality` → `data_quality`, contracts and `input_checks` → `sanity_checks` |
| `input_config` / `output_config` | each catalog entry, `path` → `filepath`, `write` flattened into `write_mode`/`merge`/`partition` |

Placeholders `${paths.input}`, `${paths.output}` and `${env}` compile to the
engine's `${input_path}`, `${output_path}` and `${environment}`.

---

## 3. Python Quickstart

### Step 1: Load a project
```python
import ducta

context = ducta.load_project("my_project", env="prod")   # nearest ducta.yaml at or above
print(context.list_pipeline_names())
pipeline = context.get_pipeline("sales_daily")
```

### Step 2: Validate and compile without a Context
```python
from pathlib import Path
from ducta.setting.project import ProjectConfigError, compile_project, validate_project

try:
    docs = compile_project(validate_project(Path("my_project"), "prod"))
except ProjectConfigError as exc:
    for problem in exc.problems:      # every problem, each with file:line
        print(problem)
```

### Step 3: Manage the Spark session
Session creation and caching are handled for you, but can be driven directly:

```python
from ducta.setting import SparkSessionManager

spark = SparkSessionManager.get_or_create_session(mode="local")
info = SparkSessionManager.get_session_info(check_health=True)
SparkSessionManager.cleanup_all()   # graceful shutdown (also runs at exit)
```
