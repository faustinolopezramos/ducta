"""The pandas engine and the process-wide reader/writer registry.

``engine: pandas`` on a dataset (or ``settings.engine: pandas`` for the project) reads
and writes it with pandas: a pipeline that never starts Spark. Spark stays the default,
and what a node returns never chooses the engine.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from ducta.gate import factories
from ducta.gate.exceptions import (
    ConfigurationError,
    FormatNotSupportedError,
    ReadOperationError,
    WriteOperationError,
)
from ducta.gate.factories import (
    ReaderFactory,
    WriterFactory,
    engine_for,
    register_reader,
    register_writer,
)
from ducta.gate.pandas_io import PandasCSVReader, PandasParquetReader, PandasParquetWriter

SRC = Path(__file__).resolve().parents[2] / "src"


def _settings(engine=None):
    manager = MagicMock()
    manager.get_nested.return_value = engine
    return manager


@pytest.fixture(autouse=True)
def _clean_registry():
    saved = {key: dict(value) for key, value in factories._GLOBAL.items()}
    yield
    factories._GLOBAL.clear()
    factories._GLOBAL.update(saved)


# ── choosing the engine ──────────────────────────────────────────────────────


def test_spark_is_the_default():
    assert engine_for({}, _settings()) == "spark"


def test_project_setting_then_dataset_wins():
    assert engine_for({}, _settings("pandas")) == "pandas"
    assert engine_for({"engine": "spark"}, _settings("pandas")) == "spark"


def test_unknown_engine_is_refused():
    with pytest.raises(ConfigurationError, match="Unknown engine 'polars'"):
        engine_for({"engine": "polars"}, _settings())
    with pytest.raises(ConfigurationError):
        register_reader("x", object, engine="duckdb")


# ── the process-wide registry ────────────────────────────────────────────────


class _Custom:
    def __init__(self, context):
        self.context = context


def test_register_reader_reaches_every_factory():
    register_reader("Custom", _Custom)
    assert isinstance(ReaderFactory({}).get_reader("custom"), _Custom)
    assert not ReaderFactory({}, engine="pandas").supports("custom")  # per engine


def test_registry_precedence_factory_then_global_then_builtin():
    from ducta.gate.readers import ParquetReader

    class _Global(_Custom):
        pass

    factory = ReaderFactory({})
    assert isinstance(factory.get_reader("parquet"), ParquetReader)
    register_reader("parquet", _Global)
    assert isinstance(factory.get_reader("parquet"), _Global)  # cache follows the class
    factory.register("parquet", _Custom)
    assert type(factory.get_reader("parquet")) is _Custom


def test_register_writer_for_the_pandas_engine():
    register_writer("feather", _Custom, engine="pandas")
    assert WriterFactory({}, engine="pandas").supports("feather")
    assert not WriterFactory({}).supports("feather")


def test_pandas_factory_says_which_engine_lacks_a_format():
    with pytest.raises(FormatNotSupportedError, match="with engine 'pandas'"):
        ReaderFactory({}, engine="pandas").get_reader("delta")


# ── pandas readers and writers ───────────────────────────────────────────────


def _frame():
    return pd.DataFrame({"id": [1, 2], "name": ["Ana", "Luis"]})


def test_overwrite_replaces_the_folder_and_reads_back(tmp_path):
    target = tmp_path / "out"
    PandasParquetWriter({}).write(_frame(), str(target), {})
    PandasParquetWriter({}).write(_frame().head(1), str(target), {"write_mode": "overwrite"})
    parts = [p.name for p in target.iterdir()]
    assert "_SUCCESS" in parts and sum(p.endswith(".parquet") for p in parts) == 1
    assert len(PandasParquetReader({}).read(str(target), {})) == 1
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]  # no staging left


def test_append_ignore_and_error(tmp_path):
    target = str(tmp_path / "out")
    writer = PandasParquetWriter({})
    writer.write(_frame(), target, {})
    writer.write(_frame(), target, {"write_mode": "append"})
    assert len(PandasParquetReader({}).read(target, {})) == 4
    writer.write(_frame().head(0), target, {"write_mode": "ignore"})
    assert len(PandasParquetReader({}).read(target, {})) == 4
    with pytest.raises(WriteOperationError, match="exists"):
        writer.write(_frame(), target, {"write_mode": "error"})


def test_merge_needs_spark(tmp_path):
    with pytest.raises(WriteOperationError, match="needs Spark"):
        PandasParquetWriter({}).write(_frame(), str(tmp_path / "o"), {"write_mode": "merge"})


def test_csv_options_as_spark_spells_them(tmp_path):
    source = tmp_path / "in.csv"
    source.write_text("id;importe\n1;10,5\n2;3,25\n", encoding="latin-1")
    frame = PandasCSVReader({}).read(
        str(source),
        {"options": {"header": "true", "sep": ";", "decimal": ",", "encoding": "latin-1"}},
    )
    assert frame["importe"].tolist() == [10.5, 3.25]


def test_reading_nothing_says_where(tmp_path):
    with pytest.raises(ReadOperationError, match="Nothing to read"):
        PandasParquetReader({}).read(str(tmp_path / "missing"), {})
    (tmp_path / "empty").mkdir()
    with pytest.raises(ReadOperationError, match="No .parquet files"):
        PandasParquetReader({}).read(str(tmp_path / "empty"), {})


def test_project_schema_accepts_engine():
    from ducta.setting.project.schema import CatalogEntry
    from ducta.setting.schemas import GlobalConfigSchema

    assert CatalogEntry.model_validate({"format": "csv", "engine": "pandas"}).engine == "pandas"
    with pytest.raises(ValueError):
        CatalogEntry.model_validate({"format": "csv", "engine": "polars"})
    assert GlobalConfigSchema.model_fields["engine"].default == "spark"


# ── acceptance: a whole run with pyspark unavailable ─────────────────────────

_BLOCK_SPARK = """
import sys
class _NoSpark:
    def find_spec(self, name, path=None, target=None):
        if name == "pyspark" or name.startswith("pyspark."):
            raise ImportError("pyspark is not installed here")
        return None
sys.meta_path.insert(0, _NoSpark())
"""


def test_a_pipeline_runs_with_checks_and_certificate_without_pyspark(tmp_path):
    blocker = tmp_path / "block"
    blocker.mkdir()
    (blocker / "sitecustomize.py").write_text(textwrap.dedent(_BLOCK_SPARK))
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(blocker), str(SRC)]),
        "MLFLOW_DISABLE_AGENT_HINT": "1",
    }

    def ducta(*args, cwd):
        return subprocess.run(
            [sys.executable, "-m", "ducta", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )

    made = ducta("init", "project", "--name", "shop", cwd=tmp_path)
    assert made.returncode == 0, made.stdout + made.stderr
    project = tmp_path / "shop"
    config = project / "ducta.yaml"
    config.write_text(
        config.read_text().replace("  mode: local", "  engine: pandas\n  mode: local", 1)
    )

    run = ducta("start", "-p", "etl", "-e", "dev", cwd=project)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]

    data = project / "data" / "dev"
    assert pd.read_parquet(data / "silver" / "etl" / "clean_data").shape[0] == 478
    (certificate,) = (data / ".ducta" / "runs").glob("*/certificate.json")
    assert json.loads(certificate.read_text())["status"] == "success"
    assert list((data / "quality" / "etl" / "transform" / "gate_results").glob("*.json"))


def test_excel_reads_the_chosen_sheet_and_never_runs_formulas(tmp_path):
    pytest.importorskip("python_calamine")
    pytest.importorskip("openpyxl")
    from ducta.gate.pandas_io import PandasExcelReader

    book = tmp_path / "book.xlsx"
    with pd.ExcelWriter(book) as excel:
        pd.DataFrame({"x": [0]}).to_excel(excel, sheet_name="Notes", index=False)
        pd.DataFrame({"a": [1, 2], "b": ["x", "=1+1"]}).to_excel(
            excel, sheet_name="Data", index=False
        )
    frame = PandasExcelReader({}).read(str(book), {"options": {"sheet": "Data"}})
    assert frame["a"].tolist() == [1, 2]
    assert frame["b"].tolist()[0] == "x" and pd.isna(frame["b"].tolist()[1])  # never computed


# ── what the pandas engine cannot do is a configuration error, before the run ──


def _validate(tmp_path, catalog, nodes, engine_line="  engine: pandas\n"):
    from ducta.setting.project.loader import validate_project

    (tmp_path / "pipelines").mkdir()
    (tmp_path / "ducta.yaml").write_text(
        "version: 2\nproject: p\npaths: {input: d, output: o}\nsettings:\n" + engine_line
    )
    (tmp_path / "catalog.yaml").write_text(catalog)
    (tmp_path / "pipelines" / "etl.yaml").write_text("requires_dates: false\nnodes:\n" + nodes)
    return validate_project(tmp_path, None)


_COPY = "  copy:\n    run: m:f\n    inputs: [raw]\n    outputs: [out]\n"


def _problems(tmp_path, catalog, nodes=_COPY, engine_line="  engine: pandas\n"):
    from ducta.setting.project.reader import ProjectConfigError

    try:
        _validate(tmp_path, catalog, nodes, engine_line)
    except ProjectConfigError as error:
        return error.problems
    return []


def test_a_spark_only_format_on_pandas_is_refused_before_the_run(tmp_path):
    problems = _problems(tmp_path, "raw: {format: csv, path: r}\nout: {format: delta, path: o}\n")
    assert any("'out' is a delta dataset on the pandas engine" in p for p in problems), problems
    assert any("engine: spark" in p for p in problems)


def test_the_dataset_engine_overrides_the_project_setting(tmp_path):
    catalog = "raw: {format: csv, path: r}\nout: {format: delta, path: o, engine: spark}\n"
    assert _problems(tmp_path, catalog) == []


def test_spark_projects_are_not_checked(tmp_path):
    catalog = "raw: {format: csv, path: r}\nout: {format: delta, path: o}\n"
    assert _problems(tmp_path, catalog, engine_line="  mode: local\n") == []


def test_merge_table_and_excel_writes_need_spark(tmp_path):
    catalog = (
        "raw: {format: excel, path: r.xlsx}\n"
        "out: {format: excel, path: o, write: {mode: merge, merge: {keys: [id]}}}\n"
        "t: {format: parquet, table: db.t}\n"
    )
    problems = _problems(tmp_path, catalog)
    assert any("write.mode merge" in p for p in problems), problems
    assert any("'t' is a table" in p for p in problems), problems
    assert any("writes 'out', a excel dataset" in p for p in problems), problems
    assert not any("'raw'" in p for p in problems), problems


def test_a_stream_on_a_pandas_dataset_is_refused(tmp_path):
    nodes = "  live:\n    kind: stream\n    stream:\n      input: raw\n      output: out\n"
    catalog = "raw: {format: json, path: r, schema: 'a INT'}\nout: {format: parquet, path: o}\n"
    problems = _problems(tmp_path, catalog, nodes)
    assert any("streams 'raw'" in p and "streams run on Spark" in p for p in problems), problems
    assert any("streams 'out'" in p for p in problems), problems


def test_a_format_registered_in_code_is_left_to_the_run(tmp_path):
    catalog = "raw: {format: feather, path: r}\nout: {format: parquet, path: o}\n"
    assert _problems(tmp_path, catalog) == []


def test_the_run_names_the_engine_when_it_lacks_a_writer():
    from ducta.gate.output.manager import DataOutputManager

    manager = DataOutputManager.__new__(DataOutputManager)
    manager.context = {}
    manager._engine_factories = {}
    manager.context_manager = MagicMock()
    manager.context_manager.get_nested.return_value = "pandas"
    manager._ctx_get = lambda key, default=None: {"out": {"format": "delta"}}
    problems = manager._unwritable_targets(["out"], "dev")
    assert problems == {"out": "Unsupported format: 'delta' on the pandas engine"}
