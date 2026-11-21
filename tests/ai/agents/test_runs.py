"""How the agents run a pipeline: ``ducta start`` in a child process (agents/runs.py)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from ducta.ai.agents import runs
from ducta.ai.agents.runs import RunOutcome, ducta_command, run_pipeline, start_args


def test_the_command_is_this_interpreter_with_safe_path():
    command = ducta_command("start", "--env", "dev")
    assert command[:3] == [sys.executable, "-P", "-c"]
    assert command[-3:] == ["start", "--env", "dev"]


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({}, ["start", "--env", "dev", "--pipeline", "etl"]),
        ({"nodes": ["a"]}, ["start", "--env", "dev", "--pipeline", "etl", "--node", "a"]),
        # Several nodes: the whole pipeline runs (one --node only).
        ({"nodes": ["a", "b"]}, ["start", "--env", "dev", "--pipeline", "etl"]),
        (
            {"reuse_upstream": True, "start_date": "2026-01-01", "end_date": "2026-01-31"},
            [
                "start",
                "--env",
                "dev",
                "--pipeline",
                "etl",
                "--reuse-upstream",
                "--start-date",
                "2026-01-01",
                "--end-date",
                "2026-01-31",
            ],
        ),
    ],
)
def test_start_args(kwargs, expected):
    assert start_args("dev", "etl", **kwargs) == expected


def _fake_run(monkeypatch, result=None, raises=None):
    seen = {}

    def run(command, **kwargs):
        seen.update(command=command, **kwargs)
        if raises is not None:
            raise raises
        return result

    monkeypatch.setattr(runs.subprocess, "run", run)
    return seen


def test_a_run_reports_its_exit_code_and_output(monkeypatch, tmp_path):
    done = subprocess.CompletedProcess([], 0, stdout="ok\n", stderr="warn\n")
    seen = _fake_run(monkeypatch, done)
    outcome = run_pipeline(tmp_path, "dev", "etl", timeout=30)
    assert outcome.ok and not outcome.locked and outcome.output == "ok\nwarn\n"
    assert seen["cwd"] == str(tmp_path) and seen["timeout"] == 30
    assert seen["command"][-4:] == ["--env", "dev", "--pipeline", "etl"]


def test_a_locked_run_is_told_apart():
    assert RunOutcome(7, "").locked and not RunOutcome(7, "").ok
    assert not RunOutcome(1, "").locked


def test_only_the_end_of_a_long_output_is_kept(monkeypatch, tmp_path):
    long = "x" * (runs._TAIL + 500) + "THE ERROR"
    _fake_run(monkeypatch, subprocess.CompletedProcess([], 1, stdout=long, stderr=""))
    outcome = run_pipeline(tmp_path, "dev", "etl")
    assert len(outcome.output) == runs._TAIL and outcome.output.endswith("THE ERROR")


def test_a_timed_out_run_is_124_with_what_it_printed(monkeypatch, tmp_path):
    _fake_run(monkeypatch, raises=subprocess.TimeoutExpired("ducta", 5, output="half way"))
    outcome = run_pipeline(tmp_path, "dev", "etl", timeout=5)
    assert outcome.exit_code == 124
    assert outcome.output.startswith("half way") and "Timed out after 5s" in outcome.output


def test_a_run_that_cannot_start_is_127(monkeypatch, tmp_path):
    _fake_run(monkeypatch, raises=OSError("no such interpreter"))
    outcome = run_pipeline(tmp_path, "dev", "etl")
    assert outcome.exit_code == 127 and "no such interpreter" in outcome.output
