"""The skill's ``check_env.py``: it never imports from the project it checks, and it
hands its probe only to a Python interpreter.

Moved here from ``tests/ai`` (2026-11-27) when the AI layer left Ducta: the script is
the skill's, and the skill stays in Ducta.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).parents[2]
    / "src"
    / "ducta"
    / "console"
    / "skills"
    / "ducta"
    / "scripts"
    / "check_env.py"
)


def _check_env():
    spec = importlib.util.spec_from_file_location("check_env", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_check_env_does_not_import_from_the_project(tmp_path):
    marker = tmp_path / "RAN.txt"
    (tmp_path / "ducta.yaml").write_text("version: 2\n")
    (tmp_path / "json.py").write_text(
        f"open({str(marker)!r}, 'w').write('the project ran')\nraise ImportError('planted')\n"
    )
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--project", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert not marker.exists()


@pytest.mark.parametrize(
    "head, expected",
    [
        ("#!/opt/venv/bin/python3.12\n", "/opt/venv/bin/python3.12"),
        (
            "#!/bin/sh\n'''exec' \"/Users/a b/venv/bin/python3\" \"$0\" \"$@\"\n' '''\n",
            "/Users/a b/venv/bin/python3",
        ),
        ("#!/bin/sh\necho not python\n", None),
        ("#!/usr/bin/ruby\n", None),
    ],
)
def test_check_env_only_hands_its_probe_to_a_python(tmp_path, head, expected):
    script = tmp_path / "ducta"
    script.write_text(head)
    assert _check_env()._ducta_python(str(script)) == expected
