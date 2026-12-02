"""``kind: ingest`` on the pandas engine: the same source, statement and checks, read
without a JVM through :mod:`ducta.gate.gateway.database`."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest

from ducta.core.execution.ingestion import IngestionExecutor


def _harness(monkeypatch, source_type="postgresql", engine="pandas"):
    read = {}

    class FakeConnector:
        def __init__(self, spec):
            read["spec"] = spec

        def read_query(self, statement):
            read["statement"] = statement
            return pd.DataFrame({"id": [1, 2]})

        def close(self):
            read["closed"] = True

    monkeypatch.setattr("ducta.gate.gateway.database.Connector", FakeConnector)
    monkeypatch.setattr("ducta.gate.gateway.database.check_spec", lambda spec, root: spec)
    connection = SimpleNamespace(
        jdbc_url="jdbc:x://h/d",
        jdbc_properties={"user": "u", "password": "p", "driver": "d"},
        connector=SimpleNamespace(
            source_type=source_type, host="db.example", port=5432, database="shop",
            username="u", password="p", tls_hint=lambda error: None,
        ),
    )  # fmt: skip
    writer = MagicMock()
    context = SimpleNamespace(
        spark=None,
        config_paths={},
        global_config={"engine": engine},
        _ingestion_managers={"config/sources.yaml": SimpleNamespace(get=lambda name: connection)},
    )
    executor = IngestionExecutor(
        context, writer, MagicMock(), settings=SimpleNamespace(ingestion={})
    )
    return executor, read, writer


def test_a_table_is_read_without_spark_and_saved(monkeypatch):
    executor, read, writer = _harness(monkeypatch)
    executor.execute(
        "n", {"source": "erp", "table": "public.orders", "where": "id > 0"}, None, None, {}
    )
    assert read["statement"] == "SELECT * FROM (SELECT * FROM public.orders WHERE id > 0) q"
    assert read["spec"].kind == "postgresql" and read["spec"].host == "db.example"
    assert read["closed"]
    saved = writer.save.call_args.args[0]
    assert list(saved["id"]) == [1, 2]


def test_a_windowed_query_is_the_checked_statement(monkeypatch):
    executor, read, _ = _harness(monkeypatch, source_type="mariadb")
    executor.execute(
        "n", {"source": "erp", "query": "SELECT id, day FROM sales", "incremental": {"column": "day"}},
        "2026-01-01", "2026-01-02", {},
    )  # fmt: skip
    assert read["statement"].startswith("SELECT * FROM (SELECT id, day FROM sales) q WHERE")
    assert read["spec"].kind == "mysql"


def test_a_source_only_spark_reads_says_so(monkeypatch):
    executor, _, _ = _harness(monkeypatch, source_type="oracle")
    with pytest.raises(ValueError, match="read with Spark only"):
        executor.execute("n", {"source": "erp", "table": "t"}, None, None, {})


def test_without_pandas_and_without_spark_it_still_needs_spark(monkeypatch):
    executor, _, _ = _harness(monkeypatch, engine=None)
    with pytest.raises(RuntimeError, match="no SparkSession"):
        executor.execute("n", {"source": "erp", "table": "t"}, None, None, {})
