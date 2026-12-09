"""The engine and the CLI work without ducta-server or anything it depends on.

The web server (API + UI) and the AI layer moved to a separate distribution,
``ducta-server``, that depends on ``ducta`` (0.4.0). Nothing Ducta runs may need them;
``ducta ai``, ``ducta ui`` and ``ducta server`` only say where they went.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from ducta.console.cli import UnifiedCLI
from ducta.console.core import ExitCode

SRC = Path(__file__).resolve().parents[1] / "src"
REPO = Path(__file__).resolve().parents[1]

#: What only ducta-server needs. Importing any of them fails in the child.
DUCTA_AI_ONLY = (
    "fastapi", "starlette", "uvicorn", "sqlalchemy", "alembic", "aiosqlite",
    "asyncpg", "psycopg2", "jwt", "bcrypt", "msgpack", "redis", "git",
    "httpx", "anthropic", "keyring", "ducta_server",
)  # fmt: skip


def _run_without_ducta_server(code: str) -> subprocess.CompletedProcess:
    blocker = textwrap.dedent(
        f"""
        import sys
        for name in {DUCTA_AI_ONLY!r}:
            sys.modules[name] = None  # `import name` now raises ImportError
        """
    )
    return subprocess.run(
        [sys.executable, "-c", blocker + textwrap.dedent(code)],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"},
        timeout=120,
    )


@pytest.mark.parametrize(
    "argv, says",
    [
        (["ui"], "ducta-server ui"),
        (["server", "start", "--port", "9"], "ducta-server server start --port 9"),
        (["ai", "new", "count orders"], "ducta-server new count orders"),
    ],
)
def test_the_moved_commands_say_where_they_went(argv, says, monkeypatch):
    from ducta.console import cli

    messages = []
    monkeypatch.setattr(cli.logger, "error", lambda msg, *a: messages.append(msg.format(*a)))
    assert UnifiedCLI().run(argv) == ExitCode.DEPENDENCY_ERROR.value
    assert "pip install ducta-server" in messages[-1] and says in messages[-1]


def _poetry(path: Path) -> dict:
    import tomllib

    return tomllib.loads(path.read_text(encoding="utf-8"))["tool"]["poetry"]


def test_ducta_has_no_server_or_ai_extra_and_no_such_dependency():
    root = _poetry(REPO / "pyproject.toml")
    assert not {"ai", "api", "database"} & set(root["extras"])
    deps = root["dependencies"]
    assert not {"fastapi", "uvicorn", "httpx", "anthropic", "keyring"} & set(deps)
    # SQLAlchemy reads source databases for `kind: ingest` on pandas: optional, in the
    # ingestion extras only — never a server's database layer.
    assert isinstance(deps.get("sqlalchemy"), dict) and deps["sqlalchemy"].get("optional")
    carriers = {e for e, pkgs in root["extras"].items() if "sqlalchemy" in pkgs}
    assert carriers <= {"ingest", "mysql", "sqlserver", "databricks-sql", "all"}, carriers
    assert "server" not in root.get("group", {})


def test_the_server_and_the_ai_layer_are_gone_from_this_tree():
    assert not (REPO / "server").exists()
    assert not (SRC / "ducta" / "ai").exists()


def test_no_image_runs_an_environment_built_under_another_path():
    """pip writes the interpreter's absolute path into every command it installs: an
    environment copied from `/envs/a` to `/envs/b` has a `ducta` that cannot start."""
    import re

    copies = re.findall(
        r"^COPY --from=\S+ (/opt/\S+/envs/\S+) (/opt/\S+/envs/\S+)$",
        (REPO / "Dockerfile").read_text(),
        re.M,
    )
    assert copies, "the images copy their Python environments"
    assert all(src == dst for src, dst in copies), copies
