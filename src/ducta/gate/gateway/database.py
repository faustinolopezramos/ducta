"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0

Read-only access to a database over SQLAlchemy, without Spark: PostgreSQL and SQLite
always; MySQL and SQL Server once their drivers are installed (``ducta[mysql]``,
``ducta[sqlserver]``). Used by ``kind: ingest`` on the pandas engine.

It only reads: PostgreSQL sessions are read-only, SQLite files are opened ``mode=ro``,
MySQL sessions are set ``READ ONLY``; statements time out. A host that is, or resolves
to, a cloud metadata address is refused; the host is resolved once and the connection
goes to the address that was checked
(:func:`ducta.gate.gateway.netguard.safe_address`).
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from ducta.gate.gateway.connector import check_jdbc_database, check_jdbc_host, check_jdbc_port
from ducta.gate.gateway.netguard import UnsafeHost, safe_address
from ducta.gate.gateway.source_errors import LandError, SourceUnreachable

#: kind -> (SQLAlchemy driver, default port, Python module the driver needs, extra to install).
DRIVERS: Dict[str, Dict[str, Any]] = {
    "postgresql": {"driver": "postgresql+psycopg2", "port": 5432, "module": "psycopg2", "extra": "ingest"},
    "mysql": {"driver": "mysql+pymysql", "port": 3306, "module": "pymysql", "extra": "mysql"},
    "sqlserver": {"driver": "mssql+pymssql", "port": 1433, "module": "pymssql", "extra": "sqlserver"},
    "sqlite": {"driver": "sqlite", "port": None, "module": "sqlite3", "extra": "ingest"},
    # Unity Catalog through a SQL warehouse (personal access token or service principal).
    "databricks": {"driver": "databricks", "port": 443, "module": "databricks.sqlalchemy",
                   "extra": "databricks-sql"},
}  # fmt: skip


STATEMENT_TIMEOUT_SECONDS = 60


@dataclass
class DatabaseSpec:
    kind: str
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = field(default=None, repr=False)
    #: SQLite: the file, relative to the workspace.
    path: Optional[str] = None
    #: Databricks: the SQL warehouse's HTTP path and the Unity Catalog catalog to browse.
    http_path: Optional[str] = None
    catalog: Optional[str] = None
    #: The address *host* resolved to when it was checked; what the driver connects to.
    #: Set by :func:`check_spec`, never stored.
    address: Optional[str] = field(default=None, repr=False)

    def public(self) -> Dict[str, Any]:
        """What may be stored and shown: everything but the password (and the address
        resolved for this connection)."""
        hidden = {"password", "address"}
        return {k: v for k, v in vars(self).items() if k not in hidden and v is not None}


def _installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:  # the parent package of a dotted name is missing
        return False


def check_spec(spec: DatabaseSpec, workspace: Path) -> DatabaseSpec:
    """Validate *spec* (and fill the default port); refuse what CONNECT will not reach."""
    if spec.kind not in DRIVERS:
        raise LandError(f"Unsupported database '{spec.kind}': choose {', '.join(DRIVERS)}.")
    info = DRIVERS[spec.kind]
    missing = [m for m in ("sqlalchemy", info["module"]) if not _installed(m)]
    if missing:
        raise LandError(
            f"{spec.kind} needs {' and '.join(missing)}: pip install \"ducta[{info['extra']}]\"."
        )
    if spec.kind == "sqlite":
        spec.path = str(_sqlite_file(spec.path, workspace))
        return spec
    if spec.kind == "databricks":
        return _check_databricks(spec)
    try:
        check_jdbc_host(spec.host)
        check_jdbc_database(spec.database)
        spec.port = check_jdbc_port(spec.port or info["port"])
    except ValueError as e:
        raise LandError(str(e)) from e
    try:
        spec.address = safe_address(str(spec.host))
    except UnsafeHost as e:
        raise LandError(str(e)) from e
    if not spec.username:
        raise LandError("Give the user name to connect with.")
    return spec


def _check_databricks(spec: DatabaseSpec) -> DatabaseSpec:
    """A workspace host, a warehouse path, a catalog and a token; the host goes through the
    network guard. Unity Catalog's own grants bound what the token reads."""
    import re

    try:
        check_jdbc_host(spec.host)
    except ValueError as e:
        raise LandError(str(e)) from e
    if not spec.http_path or not re.fullmatch(
        r"/sql/[0-9.]+/warehouses/[A-Za-z0-9]+", spec.http_path
    ):
        raise LandError("Give the SQL warehouse's HTTP path (/sql/1.0/warehouses/<id>).")
    if not spec.catalog or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", spec.catalog):
        raise LandError("Give the Unity Catalog catalog to read.")
    if not spec.password:
        raise LandError("Give a token (a personal access token or a service principal's).")
    try:
        spec.address = safe_address(str(spec.host))
    except UnsafeHost as e:
        raise LandError(str(e)) from e
    spec.port, spec.username = 443, "token"
    return spec


def _sqlite_file(path: Optional[str], workspace: Path) -> Path:
    if not path:
        raise LandError("Give the SQLite file, inside the workspace.")
    root = workspace.resolve()
    target = (root / path).resolve()
    if target != root and root not in target.parents:
        raise LandError("The SQLite file must be inside the workspace.")
    if not target.is_file():
        raise LandError(f"There is no file {path} in the workspace.")
    with target.open("rb") as f:
        if f.read(16) != b"SQLite format 3\x00":
            raise LandError(f"{path} is not a SQLite database.")
    return target


class Connector:
    """Read-only access to one database: its connection rules, and one checked query."""

    def __init__(self, spec: DatabaseSpec) -> None:
        self.spec = spec
        self.kind = spec.kind
        self._engine: Any = None

    # ── engine ──────────────────────────────────────────────────────────────

    def engine(self) -> Any:
        if self._engine is None:
            self._engine = self._make_engine()
        return self._engine

    def _make_engine(self) -> Any:
        from sqlalchemy import create_engine, event
        from sqlalchemy.engine import URL
        from sqlalchemy.pool import NullPool

        spec, info = self.spec, DRIVERS[self.spec.kind]
        if spec.kind == "sqlite":
            import sqlite3

            uri = Path(str(spec.path)).resolve().as_uri() + "?mode=ro"
            return create_engine(
                "sqlite://",
                creator=lambda: sqlite3.connect(uri, uri=True, timeout=STATEMENT_TIMEOUT_SECONDS),
                poolclass=NullPool,
            )
        if spec.kind == "databricks":
            # The name stays the host: TLS verifies it. Statements here only read; the
            # token's Unity Catalog grants bound what they can reach.
            return create_engine(
                URL.create("databricks", username="token", password=spec.password, host=spec.host,
                           port=443, query={"http_path": str(spec.http_path), "catalog": str(spec.catalog)}),
                poolclass=NullPool,
            )  # fmt: skip
        url = URL.create(
            info["driver"],
            username=spec.username,
            password=spec.password,
            # The checked address, not the name: resolving again could reach another.
            # PostgreSQL keeps the name as host (TLS verifies it) and gets hostaddr.
            host=spec.host if spec.kind == "postgresql" else (spec.address or spec.host),
            port=spec.port,
            database=spec.database,
        )
        connect_args: Dict[str, Any] = {}
        if spec.kind == "postgresql":
            ms = STATEMENT_TIMEOUT_SECONDS * 1000
            connect_args = {
                "connect_timeout": 10,
                "options": f"-c default_transaction_read_only=on -c statement_timeout={ms}",
                "application_name": "ducta-server",
            }
            if spec.address:
                connect_args["hostaddr"] = spec.address
        elif spec.kind == "mysql":
            connect_args = {"connect_timeout": 10, "read_timeout": STATEMENT_TIMEOUT_SECONDS}
        elif spec.kind == "sqlserver":
            connect_args = {"login_timeout": 10, "timeout": STATEMENT_TIMEOUT_SECONDS}
        engine = create_engine(url, connect_args=connect_args, poolclass=NullPool)
        if spec.kind == "mysql":

            @event.listens_for(engine, "connect")
            def _read_only(dbapi_connection: Any, _record: Any) -> None:
                with dbapi_connection.cursor() as cursor:
                    cursor.execute("SET SESSION TRANSACTION READ ONLY")

        return engine

    def close(self) -> None:
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None

    def _failed(self, error: Exception) -> SourceUnreachable:
        """The database's own reason, never the password."""
        text = str(getattr(error, "orig", None) or error).strip().splitlines()
        message = text[0] if text else type(error).__name__
        if self.spec.password:
            message = message.replace(self.spec.password, "***")
        return SourceUnreachable(f"The database refused the request: {message[:300]}")

    def read_query(self, statement: str) -> Any:
        """The rows of *statement*, a read-only ``SELECT`` the caller checked (an ingest
        node's composed statement), as one pandas DataFrame. The session is read-only and
        times out like every other here."""
        import pandas as pd
        from sqlalchemy import text

        try:
            with self.engine().connect() as conn:
                return pd.read_sql(text(statement), conn)
        except Exception as e:  # noqa: BLE001 — every driver raises its own errors
            raise self._failed(e) from e
