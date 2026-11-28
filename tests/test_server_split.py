"""The engine and the CLI work without ducta-ai or anything it depends on.

The web server (API + UI) and the AI layer moved to a separate distribution,
``ducta-ai``, that depends on ``ducta`` (0.4.0). Nothing Ducta runs may need them;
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

#: What only ducta-ai needs. Importing any of them fails in the child.
DUCTA_AI_ONLY = (
    "fastapi", "starlette", "uvicorn", "sqlalchemy", "alembic", "aiosqlite",
    "asyncpg", "psycopg2", "jwt", "bcrypt", "msgpack", "redis", "git",
    "httpx", "anthropic", "keyring", "ducta_ai", "ducta_server",
)  # fmt: skip


def _run_without_ducta_ai(code: str) -> subprocess.CompletedProcess:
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


def test_the_shared_services_import_without_ducta_ai():
    result = _run_without_ducta_ai(
        """
        import importlib, pkgutil
        import ducta.intent, ducta.project_store, ducta.runs
        for package in (ducta.intent, ducta.project_store, ducta.runs):
            for m in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
                importlib.import_module(m.name)
        importlib.import_module("ducta.console.cli")
        print("ok")
        """
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_a_project_is_read_and_its_runs_found_without_ducta_ai(tmp_path):
    root = tmp_path / "shop"
    assert UnifiedCLI().run(["init", "project", "--name", "shop", "--path", str(root)]) == 0
    result = _run_without_ducta_ai(
        f"""
        from pathlib import Path
        from ducta.project_store.store import V2ProjectStore
        from ducta.runs.certificates import certificates
        from ducta.runs.context import load_project_context

        root = Path({str(root)!r})
        store = V2ProjectStore.detect(root)
        assert store is not None and store.project().pipelines
        assert load_project_context(root, "dev") is not None
        assert list(certificates(root, None)) == []
        print("ok")
        """
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.parametrize(
    "argv, says",
    [
        (["ui"], "ducta-ai ui"),
        (["server", "start", "--port", "9"], "ducta-ai server start --port 9"),
        (["ai", "new", "count orders"], "ducta-ai new count orders"),
    ],
)
def test_the_moved_commands_say_where_they_went(argv, says, monkeypatch):
    from ducta.console import cli

    messages = []
    monkeypatch.setattr(cli.logger, "error", lambda msg, *a: messages.append(msg.format(*a)))
    assert UnifiedCLI().run(argv) == ExitCode.DEPENDENCY_ERROR.value
    assert "pip install ducta-ai" in messages[-1] and says in messages[-1]


def test_compiling_with_a_model_says_where_it_went(monkeypatch, tmp_path):
    from ducta.console.commands import intent_cmds

    (tmp_path / "ducta.yaml").write_text("version: 2\nproject: p\n")
    monkeypatch.chdir(tmp_path)
    messages = []
    monkeypatch.setattr(
        intent_cmds.logger, "error", lambda msg, *a: messages.append(msg.format(*a))
    )
    assert UnifiedCLI().run(["compile", "daily"]) == ExitCode.DEPENDENCY_ERROR.value
    assert "ducta-ai compile daily" in messages[-1]
    assert "ducta compile --stub daily" in messages[-1]


def _poetry(path: Path) -> dict:
    import tomllib

    return tomllib.loads(path.read_text(encoding="utf-8"))["tool"]["poetry"]


def test_ducta_has_no_server_or_ai_extra_and_no_such_dependency():
    root = _poetry(REPO / "pyproject.toml")
    assert not {"ai", "api", "database"} & set(root["extras"])
    deps = set(root["dependencies"])
    assert not {"fastapi", "uvicorn", "sqlalchemy", "httpx", "anthropic", "keyring"} & deps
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
