"""``ducta`` with no command: where you are and what to type next.

Outside a project it says how to start; in one it names the pipelines and the next
commands; in a broken one it says so and points to ``ducta check``.
"""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from ducta.console import home
from ducta.console.ux import view

PROJECT = "version: 2\nproject: shop\npaths: {input: data, output: out}\n"
ENVS = "environments: {dev: {}, prod: {}}\n"
PIPELINE = (
    "requires_dates: false\nnodes:\n  {name}_node:\n    run: m:f\n    inputs: {{df: raw.a}}\n"
)


def _project(root, ducta_yaml=PROJECT + ENVS, pipelines=("etl", "sales")):
    (root / "pipelines").mkdir()
    (root / "ducta.yaml").write_text(ducta_yaml)
    (root / "catalog.yaml").write_text("raw.a: {format: csv, path: data/a}\n")
    for name in pipelines:
        (root / "pipelines" / f"{name}.yaml").write_text(PIPELINE.format(name=name))
    return root


@pytest.fixture
def screen(monkeypatch):
    buffer = io.StringIO()
    console = Console(file=buffer, width=200, color_system=None)
    monkeypatch.setattr(view, "console", lambda: console)
    return buffer


class TestProjectSummary:
    def test_outside_a_project_there_is_none(self, tmp_path):
        assert home.project_summary(tmp_path) is None

    def test_a_project_names_its_pipelines_and_environments(self, tmp_path):
        summary = home.project_summary(_project(tmp_path))
        assert summary.name == "shop"
        assert summary.pipelines == ["etl", "sales"]
        assert summary.environments == ["dev", "prod"]
        assert summary.problem is None

    def test_it_is_found_from_a_subfolder(self, tmp_path):
        _project(tmp_path)
        (tmp_path / "pipelines" / "deep").mkdir()
        assert home.project_summary(tmp_path / "pipelines" / "deep").root == tmp_path

    def test_a_broken_project_is_still_here_with_its_problem(self, tmp_path):
        _project(tmp_path, ducta_yaml=PROJECT + "unknown_key: 1\n")
        summary = home.project_summary(tmp_path)
        assert summary.root == tmp_path
        assert summary.problem


class TestPipelineHints:
    def test_they_name_the_pipelines_and_a_command_in_dev(self, tmp_path):
        hints = home.pipeline_hints(str(_project(tmp_path)))
        assert hints == [("pipelines", "etl, sales"), ("e.g.", "ducta start -e dev -p etl")]

    def test_without_a_dev_environment_the_example_uses_base(self, tmp_path):
        hints = home.pipeline_hints(str(_project(tmp_path, ducta_yaml=PROJECT)))
        assert hints[1] == ("e.g.", "ducta start -e base -p etl")

    def test_nothing_to_suggest_outside_a_project(self, tmp_path):
        assert home.pipeline_hints(str(tmp_path)) == []


class TestPrintHome:
    def test_outside_a_project_it_says_how_to_start(self, tmp_path, monkeypatch, screen):
        monkeypatch.chdir(tmp_path)
        home.print_home()
        out = screen.getvalue()
        assert "no project here" in out
        assert "ducta init project --name my_project" in out

    def test_in_a_project_it_names_the_next_commands(self, tmp_path, monkeypatch, screen):
        monkeypatch.chdir(_project(tmp_path))
        home.print_home()
        out = screen.getvalue()
        assert "2 pipeline(s): etl, sales" in out
        assert "environments: base, dev, prod" in out
        assert "ducta start -e dev -p etl" in out

    def test_in_a_broken_project_it_points_to_check(self, tmp_path, monkeypatch, screen):
        monkeypatch.chdir(_project(tmp_path, ducta_yaml=PROJECT + "unknown_key: 1\n"))
        home.print_home()
        out = screen.getvalue()
        assert "the project does not load" in out
        assert "ducta check" in out
