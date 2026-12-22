# Ducta Gate

> **The secure, centralized Input/Output (I/O) engine of Ducta.** It abstracts physical storage and database interactions into a unified, high-performance interface that seamlessly supports **Apache Spark**, **Pandas**, and **Polars** DataFrames.

## At a glance

| | |
|---|---|
| **Purpose** | Unified, secure DataFrame read/write across formats and engines, plus a JDBC gateway |
| **Layer** | Physical I/O engine |
| **Depends on** | `mlrun` (data fingerprinting); `core.ledger` (best-effort, to record evidence gaps); `setting` only lazily (`find_nearest_project`, for a sources file's `.env`) — it cannot import `setting` when it loads (see `constants.py`) |
| **Used by** | `core` (node input loading and output persistence), `check` (reading datasets), `setting` (connections), `stream` (MERGE, predicates) |
| **Key entry points** | `InputLoader`, `DataOutputManager`, `ConnectionManager`, `handoff` |
| **Install** | `pip install "ducta[spark]"` (`ingest`, `mysql`, `sqlserver` for `kind: ingest` on pandas) |

## Where it fits

```mermaid
flowchart TD
    console["console · CLI"] --> core
    setting["setting · Config foundation"] --> core["core · Orchestration"]
    core --> gate["gate · Data I/O"]
    core --> stream["stream · Streaming"]
    core --> check["check · Data quality"]
    core --> mlrun["mlrun · MLOps"]
    style gate fill:#4f46e5,stroke:#312e81,color:#fff
```

---

## Layout

| Module | What it does | Needs |
|---|---|---|
| `readers.py`, `writers.py`, `input.py`, `output/`, `factories.py` | Spark (and pandas/Polars) DataFrame I/O of pipelines | `spark` |
| `pandas_io.py` | The pandas engine's reads and writes | `local`, `excel` |
| `gateway/` | JDBC sources; the read-only database reader of `kind: ingest` on pandas; `netguard` refuses metadata and (optionally) private hosts | `ingest`, `mysql`, `sqlserver`, `databricks-sql` |
| `sql/` | `sanitize`: the denylist for configured SQL | `sqlglot` |
| `notebook.py` | `ducta.read_dataset(name, env=, as_pandas=)`: a catalog dataset read as a node would read it, for notebooks | the dataset's engine |

`ducta.gate` imports its names lazily: importing a submodule does not load Spark.

## 1. Overview

### For Non-Technical Users
In modern data platforms, data lives across disjointed locations (such as databases, spreadsheets, and cloud storage) and in different formats. Ducta Gate serves as the **secure delivery gateway** for your data pipelines:
*   **Concurrently fetches** data from multiple sources so your workflows start faster.
*   **Monitors consistency** by checking signatures (fingerprints) to ensure data has not unexpectedly changed since the last run.
*   **Safely stores** your processed results, preventing unauthorized operations or unsafe database queries.

### For Technical Users
Ducta Gate acts as the physical layer of the Ducta ecosystem, implementing:
*   **Unified DataFrame I/O**: Simplifies data reading and writing across formats while auto-converting between Pandas, Polars, and Spark.
*   **In-Memory Lifecycle Optimization**: Skips disk I/O between dependent nodes by caching Spark DataFrames in RAM (`MEMORY_AND_DISK`) using the `handoff` mechanism.
*   **Robust Security**: Evaluates SQL queries through AST parsing (`sqlglot`) to block write/modify operations (e.g., `DROP`, `DELETE`, `INSERT`) at the gate level.
*   **Declarative JDBC Gateway**: Dynamically downloads and registers required database driver JARs (e.g., PostgreSQL, SQL Server, Snowflake) based on clean configuration files.

---

## 2. Configuration & Schemas

Users declare datasets once in the project's `catalog.yaml` (see
`docs/configuration.rst`). `ducta.setting.project.loader` compiles the catalog
into the two documents Gate reads — `input_config` and `output_config` — with
`path` becoming `filepath` and the `write:` block flattened into
`write_mode`, `merge`, `partition`, … — everything below is what Gate sees at
runtime.

### Engine settings Gate reads
Set under `settings:` in `ducta.yaml` (compiled into `global_config`):
*   **`mode`** (*local* | *databricks* | *distributed*): Controls local directory creation vs. cloud storage defaults.
*   **`in_memory_handoff`** (*boolean*, default `false`): Enables memory caching for sequential nodes. **Mind the memory profile, which differs by engine:** Spark frames are persisted `MEMORY_AND_DISK`, so they spill rather than exhaust the heap. Pandas frames have no such valve — each handed-off frame is held as a deep copy for the whole run (and `take()` returns another copy per read), with no eviction once the last consumer has read it. Peak memory therefore grows with the number of handed-off nodes, so enable it for pandas pipelines only when the working set comfortably fits in RAM.
*   **`max_input_workers`** (*integer*): Concurrency limit for parallel reading.
*   **`enable_data_fingerprinting`** (*boolean*): Generates dataset hashes for data quality auditing.
*   **`fingerprint_policy`** (*record* | *warn* | *fail*): Severity policy when data drift is detected.

### Datasets
*   **Reading**: `format` (CSV, Parquet, Delta, JSON, XML, ORC, Avro, Query, …), `path`, `options`, `schema` (DDL), `read: {version | timestamp}` (Delta time travel), and `incremental: {column: <date column>}` — read only rows with that column between the run's `start_date` and `end_date` (pushed down to the source) and fingerprint only that window.
*   **Writing**: `write: {mode, merge, partition, options, overwrite_strategy, …}`, with `mode` one of overwrite, append, ignore, error, merge. A dataset named `schema.sub_folder.table_name` without a `path` is written to `<paths.output>/<env>/<schema>/<sub_folder>/<table_name>`. `dataset_location(context, name, env)` (`output/paths.py`) returns the `(path, format)` a run in that environment reads or writes for a catalog name — the declared path, or that conventional one; the path is None for a table.

```yaml
# catalog.yaml
user_records:
  format: csv
  path: ${paths.input}/users.csv
  options: {header: true, inferSchema: true}
core.analytics.cleaned_users:           # → data/processed/dev/core/analytics/cleaned_users under --env dev
  format: parquet
  write: {mode: overwrite, partition: [country]}
```

### MERGE / upsert (Delta)

```yaml
# catalog.yaml
gold.sales.customers:
  format: delta
  write:
    mode: merge
    merge:
      keys: [customer_id]                # required
      when_matched: update_all           # update_all | {update: [cols]} | ignore
      when_not_matched: insert_all       # insert_all | ignore
      delete_when: "s._op = 'D'"         # optional (CDC); s = incoming batch, t = target
      schema_evolution: false
```

* The first run creates the table; later runs merge into it.
* Keys match **null-safely** (`<=>`), so re-running the same batch is idempotent
  even for rows with NULL keys.
* Duplicate keys in the incoming batch fail the write **before** merging, naming
  the keys — instead of Delta's "multiple source rows matched".
* Rows flagged by `delete_when` are deleted when matched and never inserted.
* The commit's `operationMetrics` (rows inserted/updated/deleted) are recorded in
  the run certificate. Preflight rejects `merge` on a non-Delta format.
* Needs the `delta-spark` Python package (`pip install "ducta[delta]"`). A local
  session gets the matching Delta jar automatically when any dataset uses
  `format: delta`, in the catalog or on a stream node (override with
  `settings.delta_package`; a `spark.jars.packages` of the project is added to it).

---

## 3. Python Quickstart


### Step 1: Load a project & initialize Gate

```python
import ducta
from ducta.gate import InputLoader, DataOutputManager

context = ducta.load_project("path/to/project", env="dev")   # validated Context

# Initialize Gate modules
loader = InputLoader(context)
writer = DataOutputManager(context)
```

### Step 2: Parallel Input Loading
Load inputs concurrently for a pipeline processing node:

```python
node = {
    "name": "prepare_analytics",
    "input": ["user_records", "sales_data"],
    # Check every input resolves before loading any of them.
    "fail_fast": True,
    # ...and what that check means when one does not. "skip" (the default)
    # raises MissingDependencyError, which the DAG coordinator treats as a skip
    # and cascades onto this node's descendants; "fail" aborts the run instead.
    # `fail_fast` only decides *whether* to pre-check — it never decided this.
    "on_missing_input": "skip",
}

# Concurrently loaded and validated
user_df, sales_df = loader.load_inputs(node)
```

### Step 3: Output Serialization
Save DataFrames securely (Ducta Gate converts Polars/Pandas data to Spark automatically):

```python
node = {
    "name": "prepare_analytics",
    "output": ["core.analytics.cleaned_users"]
}

# Persists output and registers it in memory (handoff) for downstream tasks
writer.save_output(env="dev", node=node, dataframe=user_df)
```

### Step 4: Secure Database Connection (JDBC Gateway)
A `Connection` gives Spark what it needs to read a declared source; a `kind: ingest`
node does this for you. A query is checked first, as Ducta checks every query it runs:

```python
import os
from pathlib import Path

from ducta.gate.gateway import ConnectionManager
from ducta.gate.sql import SQLSanitizer

# The source's credentials: <SOURCE NAME>_USER / _PASSWORD (environment or the project's .env)
os.environ["ANALYTICS_DB_USER"] = "admin"
os.environ["ANALYTICS_DB_PASSWORD"] = "secret"

# Initialize using sources config (downloads driver JAR dynamically)
manager = ConnectionManager(config_path=Path("sources.yaml"))
connection = manager.get("analytics_db")
connection.test_connection()          # True, False, or None when it could not be tested

# Only SELECT/WITH pass; DELETE, DROP, INSERT… raise ConfigurationError.
query = SQLSanitizer.sanitize_query("SELECT id, name FROM dev.users")
df = spark.read.jdbc(connection.jdbc_url, f"({query}) q", properties=connection.jdbc_properties)
```
