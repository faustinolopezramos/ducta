# Ducta Test Suite

Executable tests for every module. The suite is **engine-light**: almost every
test exercises pure Python logic (configuration parsing and validation,
dependency resolution, security sanitizers, data-quality checks over pandas,
MLOps bookkeeping, SSRF guards) and runs **without a PySpark/JVM
environment**. Tests that genuinely need Spark are marked `@pytest.mark.spark`
and skip automatically when `pyspark` is absent; tests that touch the network
are marked `network`.

## Running

```bash
# Everything, in one process
poetry run pytest

# A single module's suite
poetry run pytest tests/core
poetry run pytest tests/check tests/mlrun tests/stream tests/console tests/stages

# With coverage (the CLI, run and sweep workers the tests start are measured too)
poetry run pytest --cov
```

Coverage follows Python subprocesses (`[tool.coverage.run] patch = ["subprocess"]`).
The root `conftest.py` puts `src/` on `PYTHONPATH`, so every
subprocess imports this checkout, never a Ducta installed in the interpreter.

## Writing tests

- One file per behaviour, named after it: `test_stream_restarts.py`,
  `test_protected_env_spellings.py`. No dates or review names in file names; the
  docstring can say where a regression came from.
- Helpers and fixtures several files share go in a `<topic>_support.py` module next
  to them (pytest does not collect it), imported as
  `from tests.stream.stream_restart_support import make_manager`. A fixture used only
  as a parameter needs `# noqa: F401` on its import.
- `pytest.raises` names the exception the code raises, never `Exception`.

`pyproject.toml` sets `pythonpath = ["src", "."]`, so tests always run against the
local working copy regardless of any editable install.

## Layout

| Path | Module under test | Focus |
|------|-------------------|-------|
| `tests/core/` | `ducta.core` | dependency DAG resolution, retry policy, sweep expansion, **Run Certificate** hashing/signing/tamper-detection, executors, secure module import |
| `tests/setting/` | `ducta.setting` | the strict project schema, loaders, `Context`, settings and environment variables |
| `tests/gate/` | `ducta.gate` | readers, writers, connections, SQL sanitizer, JDBC drivers |
| `tests/check/` | `ducta.check` | `DFAdapter` (pandas), built-in quality checks, `QualityGateEvaluator` scoring and blocking |
| `tests/mlrun/` | `ducta.mlrun` | data fingerprinting, reproducible splits, `MLOpsConfig`, the model registry, hyperparameter search |
| `tests/stream/` | `ducta.stream` | the plan, topological sort and cycle detection, checkpoint paths, `QueryHealthMonitor`, restarts, the journal |
| `tests/console/` | `ducta.console` | CLI parsers and commands, date parsing, exit codes |
| `tests/stages/` | `ducta.core.stages` | declarative `steps:`: compiled, refused with reasons, run on DuckDB and on Spark (Connect included) |
| `tests/skill/` | `ducta.console.skills` | the agent skill and its evals |
| `tests/integration/` | engine end to end | pipeline runs, Delta merge, fingerprints, I/O round trips (need Spark) |
| `tests/test_*.py` | the package as a whole | architecture (import rules), public API, working without ducta-server, packaging, runtime checks |

## Environment notes

- Test deps: `poetry install --extras all`, as CI (without Spark, e.g. on plain
  Windows: `--extras "local excel steps signing mlops"`; see CONTRIBUTING.md). A bare
  `poetry install` leaves out pyarrow and the Parquet tests fail. The AI layer and
  the web server, and their tests, are in the separate ducta-server repository.
- Optional deps that gate some tests: `pyspark`, `delta-spark`, `polars`,
  `sqlglot`, `mlflow` (absent → the relevant paths are skipped or exercised via
  their pure-Python fallbacks).
- Fixtures that write data use CSV (parquet needs `pyarrow`/`fastparquet`).

## A note on the `setting`/`gate` suites

Their `conftest.py` files install stand-ins for **missing** optional packages
(`pyspark`, `polars`…) so the modules import; a package that is installed is
never replaced. Run in one process with the real dependencies installed, the whole
suite passes.

Because of those stand-ins, `pytest.importorskip("pyspark")` alone finds the fake and
does not skip. Write `pytest.importorskip("pyspark", minversion="3.5")`: the fake has
no `__version__`, so the test skips when the real package is missing.

On macOS, torch and xgboost each bring their own OpenMP runtime and crash a process
that loads both. Tests that would load torch without needing it keep it out
(`sys.modules["torch"] = None`), so the whole suite runs in one process.
