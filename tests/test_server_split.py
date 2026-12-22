"""The engine and the CLI work without ducta-server or anything it depends on.

The web server (API + UI) and the AI layer moved to a separate distribution,
``ducta-server``, that depends on ``ducta`` (0.4.0). Nothing Ducta runs may need them,
and ``ducta ai``, ``ducta ui`` and ``ducta server`` are not Ducta commands.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ducta.console.cli import UnifiedCLI
from ducta.console.core import ExitCode

SRC = Path(__file__).resolve().parents[1] / "src"
REPO = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", ["ui", "server", "ai"])
def test_the_platform_commands_are_not_ducta_commands(name):
    # They are ducta-server's (`ducta-server ui`, ...); 0.4.0 removed the notices too.
    from ducta.console.parser import UnifiedArgumentParser

    with pytest.raises(SystemExit):
        UnifiedArgumentParser.create().parse_args([name])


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
