"""``ducta.gate.gateway.database``: the read-only database access behind ``kind: ingest``
on the pandas engine. SQLite runs for real; the network database kinds are checked
without connecting (their names resolve through a fake table)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("sqlalchemy")

from ducta.gate.gateway import database, netguard  # noqa: E402
from ducta.gate.gateway.database import Connector, DatabaseSpec, check_spec  # noqa: E402
from ducta.gate.gateway.source_errors import LandError, SourceUnreachable  # noqa: E402


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        conn.execute("CREATE TABLE orders (id INTEGER, amount REAL)")
        conn.executemany("INSERT INTO orders VALUES (?, ?)", [(1, 9.5), (2, 20.0)])
    (tmp_path / "notes.txt").write_text("not a database")
    return tmp_path


@pytest.fixture
def dns(monkeypatch):
    table = {"db.example.com": ["203.0.113.10"], "bad.example.com": ["169.254.169.254"]}
    monkeypatch.setattr(netguard, "resolved_addresses", lambda host: table.get(host, []))


class TestSqlite:
    def test_reads_rows_into_a_frame(self, workspace):
        spec = check_spec(DatabaseSpec(kind="sqlite", path="shop.db"), workspace)
        connector = Connector(spec)
        try:
            frame = connector.read_query("SELECT id, amount FROM orders ORDER BY id")
        finally:
            connector.close()
        assert frame.to_dict("records") == [{"id": 1, "amount": 9.5}, {"id": 2, "amount": 20.0}]

    def test_the_file_is_opened_read_only(self, workspace):
        connector = Connector(check_spec(DatabaseSpec(kind="sqlite", path="shop.db"), workspace))
        try:
            with pytest.raises(SourceUnreachable, match="refused the request"):
                connector.read_query("DELETE FROM orders")
        finally:
            connector.close()
        with sqlite3.connect(workspace / "shop.db") as conn:
            assert conn.execute("SELECT COUNT(*) FROM orders").fetchone() == (2,)

    def test_a_failed_query_hides_nothing_but_the_password(self, workspace):
        spec = check_spec(DatabaseSpec(kind="sqlite", path="shop.db"), workspace)
        spec.password = "orders"  # appears in the driver's message: "no such table: orders…"
        connector = Connector(spec)
        try:
            with pytest.raises(SourceUnreachable) as raised:
                connector.read_query("SELECT * FROM missing_orders")
        finally:
            connector.close()
        assert "orders" not in str(raised.value) and "***" in str(raised.value)

    @pytest.mark.parametrize(
        "path, message",
        [
            (None, "Give the SQLite file"),
            ("../outside.db", "inside the workspace"),
            ("nope.db", "There is no file"),
            ("notes.txt", "is not a SQLite database"),
        ],
    )
    def test_the_file_is_checked(self, workspace, path, message):
        with pytest.raises(LandError, match=message):
            check_spec(DatabaseSpec(kind="sqlite", path=path), workspace)


class TestNetworkKinds:
    def test_an_unknown_kind_lists_the_supported_ones(self, tmp_path):
        with pytest.raises(LandError, match="Unsupported database 'oracle'"):
            check_spec(DatabaseSpec(kind="oracle"), tmp_path)

    def test_a_missing_driver_names_the_extra(self, tmp_path, monkeypatch):
        monkeypatch.setattr(database, "_installed", lambda module: module != "pymysql")
        with pytest.raises(LandError, match=r"ducta\[mysql\]"):
            check_spec(DatabaseSpec(kind="mysql", host="db.example.com"), tmp_path)

    def test_the_default_port_and_the_checked_address_are_filled(self, tmp_path, dns, monkeypatch):
        monkeypatch.setattr(database, "_installed", lambda module: True)
        spec = check_spec(
            DatabaseSpec(kind="postgresql", host="db.example.com", database="shop", username="u"),
            tmp_path,
        )
        assert (spec.port, spec.address) == (5432, "203.0.113.10")
        assert "address" not in spec.public() and "password" not in spec.public()

    def test_a_host_resolving_to_metadata_is_refused(self, tmp_path, dns, monkeypatch):
        monkeypatch.setattr(database, "_installed", lambda module: True)
        with pytest.raises(LandError, match="metadata"):
            check_spec(
                DatabaseSpec(kind="postgresql", host="bad.example.com", database="s", username="u"),
                tmp_path,
            )

    def test_a_user_name_is_required(self, tmp_path, dns, monkeypatch):
        monkeypatch.setattr(database, "_installed", lambda module: True)
        with pytest.raises(LandError, match="user name"):
            check_spec(
                DatabaseSpec(kind="postgresql", host="db.example.com", database="s"), tmp_path
            )

    @pytest.mark.parametrize(
        "changes, message",
        [
            ({"http_path": "/wrong"}, "HTTP path"),
            ({"catalog": "1bad"}, "Unity Catalog catalog"),
            ({"password": None}, "token"),
        ],
    )
    def test_databricks_needs_a_warehouse_a_catalog_and_a_token(
        self, tmp_path, dns, monkeypatch, changes, message
    ):
        monkeypatch.setattr(database, "_installed", lambda module: True)
        fields = {
            "kind": "databricks",
            "host": "db.example.com",
            "http_path": "/sql/1.0/warehouses/abc123",
            "catalog": "main",
            "password": "dapi-token",
            **changes,
        }
        with pytest.raises(LandError, match=message):
            check_spec(DatabaseSpec(**fields), tmp_path)

    def test_databricks_connects_as_token_on_443(self, tmp_path, dns, monkeypatch):
        monkeypatch.setattr(database, "_installed", lambda module: True)
        spec = check_spec(
            DatabaseSpec(
                kind="databricks",
                host="db.example.com",
                http_path="/sql/1.0/warehouses/abc123",
                catalog="main",
                password="dapi-token",
            ),
            tmp_path,
        )
        assert (spec.port, spec.username, spec.address) == (443, "token", "203.0.113.10")
