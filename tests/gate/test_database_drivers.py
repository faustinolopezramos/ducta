"""A missing driver says which extra installs it, and the extras really carry it."""

from __future__ import annotations

import importlib.util
import tomllib
from pathlib import Path

import pytest

from ducta.gate.gateway import database
from ducta.gate.gateway.source_errors import LandError

REPO = Path(__file__).resolve().parents[2]
EXTRA = {
    "postgresql": "ingest",
    "mysql": "mysql",
    "sqlserver": "sqlserver",
    "databricks": "databricks-sql",
    "sqlite": "ingest",
}


def _without(monkeypatch, *missing: str) -> None:
    real = importlib.util.find_spec

    def find_spec(name, *args, **kwargs):
        if name in missing:
            return None
        if name.split(".")[0] in missing:  # as importing a submodule of a missing package
            raise ModuleNotFoundError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(database.importlib.util, "find_spec", find_spec)


@pytest.mark.parametrize("kind", sorted(EXTRA))
def test_without_sqlalchemy_the_error_names_the_extra(kind, monkeypatch, tmp_path):
    _without(monkeypatch, "sqlalchemy")
    with pytest.raises(LandError) as raised:
        database.check_spec(database.DatabaseSpec(kind=kind), tmp_path)
    assert f'pip install "ducta[{EXTRA[kind]}]"' in str(raised.value)


@pytest.mark.parametrize(
    "kind, module", [("postgresql", "psycopg2"), ("mysql", "pymysql"), ("databricks", "databricks")]
)
def test_without_the_driver_the_error_names_the_extra(kind, module, monkeypatch, tmp_path):
    _without(monkeypatch, module)
    with pytest.raises(LandError) as raised:
        database.check_spec(database.DatabaseSpec(kind=kind), tmp_path)
    assert f'pip install "ducta[{EXTRA[kind]}]"' in str(raised.value)


@pytest.mark.parametrize(
    "extra, packages",
    [
        ("ingest", {"sqlalchemy", "psycopg2-binary"}),
        ("mysql", {"sqlalchemy", "pymysql"}),
        ("sqlserver", {"sqlalchemy", "pymssql"}),
    ],
)
def test_each_extra_installs_its_reader_and_driver(extra, packages):
    poetry = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["poetry"]
    assert packages <= set(poetry["extras"][extra])
    assert all(poetry["dependencies"][p]["optional"] for p in packages)
