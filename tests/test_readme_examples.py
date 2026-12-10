"""The quickstarts of the module READMEs run as written.

A README example is copied before it is read: the check README taught a custom check
that could not be instantiated and a ``null_rate`` call whose parameters were silently
ignored. Each quickstart below runs in a fresh process (a custom check registers itself
globally) and an empty folder, with only the files the text says it reads.
"""

from __future__ import annotations

import pickle
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _steps(readme: Path, numbers: list[int]) -> str:
    """The python blocks of ``### Step <n>`` in *readme*, joined in order."""
    text = readme.read_text(encoding="utf-8")
    code = []
    for number in numbers:
        match = re.search(
            rf"### Step {number}:[^\n]*\n(?:[^\n]*\n)*?```python\n(.*?)```", text, re.S
        )
        assert match, f"{readme.name}: no python block under 'Step {number}'"
        code.append(match.group(1))
    return "\n".join(code)


def _run(code: str, cwd: Path) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, capture_output=True, text=True, timeout=300
    )
    assert result.returncode == 0, result.stderr[-3000:]
    return result.stdout


def test_the_check_quickstart_runs(tmp_path):
    out = _run(_steps(ROOT / "src/ducta/check/README.md", [1, 2, 3, 4]), tmp_path)
    assert "Null rate exceeds 0.0%" in out
    assert "['duplicates']" in out
    assert "GateAction.PASS" in out


def test_the_mlrun_quickstart_runs(tmp_path):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    (tmp_path / "data").mkdir()
    pd.DataFrame(
        {"event_date": pd.date_range("2026-01-01", periods=20), "units": range(20)}
    ).to_parquet(tmp_path / "data" / "sales.parquet")
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "sales_model.pkl").write_bytes(pickle.dumps({"model": 1}))
    (tmp_path / "config" / "ml").mkdir(parents=True)
    (tmp_path / "config" / "ml" / "hyperparams.yml").write_text(
        "train_model:\n"
        "  algorithm: random\n"
        "  n_trials: 5\n"
        "  objective: {metric: val_rmse, type: minimize}\n"
        "  search_space:\n"
        "    n_estimators: {min: 10, max: 100}\n"
    )
    out = _run(_steps(ROOT / "src/ducta/mlrun/README.md", [1, 2, 3, 4, 5]), tmp_path)
    assert "random 5 5 minimize" in out
