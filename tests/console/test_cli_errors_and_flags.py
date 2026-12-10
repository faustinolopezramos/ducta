"""CLI errors say where they happened; verbosity flags and mistyped environments."""

from __future__ import annotations

import textwrap
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest


class TestAUserErrorShowsWhereItHappened:
    def test_the_users_file_and_line_without_verbose(self, tmp_path, monkeypatch):
        from ducta.console.ux.error_analyzer import classify_error

        module = tmp_path / "pipelines" / "etl.py"
        module.parent.mkdir()
        module.write_text(
            textwrap.dedent(
                """
                def transform(df):
                    row = {}
                    return row["boom_column"]
                """
            )
        )
        monkeypatch.chdir(tmp_path)
        namespace: Dict[str, Any] = {}
        exec(compile(module.read_text(), str(module), "exec"), namespace)
        try:
            namespace["transform"](None)
        except KeyError as error:
            analysis = classify_error(str(error), error)

        assert analysis["python_location"] == {"file": "pipelines/etl.py", "line": "4"}


class TestVerbosityAfterAnyCommand:
    @pytest.mark.parametrize(
        "argv",
        [
            ["check", "-e", "dev", "-q"],
            ["list", "-v"],
            ["config", "show", "-e", "dev", "-q"],
            ["certify", "list", "-v"],
            ["model", "list", "-q"],
        ],
    )
    def test_accepted(self, argv):
        from ducta.console.parser import UnifiedArgumentParser

        parsed = UnifiedArgumentParser.create().parse_args(argv)
        assert getattr(parsed, "quiet", False) or getattr(parsed, "verbose", False)

    def test_before_the_command_is_not_overwritten(self):
        from ducta.console.parser import UnifiedArgumentParser

        parsed = UnifiedArgumentParser.create().parse_args(["-q", "check"])
        assert parsed.quiet


class TestAMistypedEnvironment:
    @pytest.fixture
    def project(self, tmp_path):
        from ducta.console.templates import TemplateGenerator, TemplateType

        TemplateGenerator(tmp_path).generate_project(TemplateType.MEDALLION_BASIC, "p")
        return tmp_path

    def test_a_typo_of_a_declared_one_is_refused(self, project):
        from ducta.setting.project.loader import load_project_v2
        from ducta.setting.project.overlay import EnvironmentTypoError

        with pytest.raises(EnvironmentTypoError) as caught:
            load_project_v2(project, "prdo")
        assert caught.value.suggestion == "prod"
        assert caught.value.exit_code == 3

    @pytest.mark.parametrize("env", ["base", "ci", "sandbox_ana", "dev", "PROD"])
    def test_other_names_still_load(self, project, env):
        from ducta.setting.project.loader import load_project_v2

        assert load_project_v2(project, env) is not None

    def test_the_cli_exits_3(self, project, monkeypatch):
        from ducta.console.cli import UnifiedCLI

        monkeypatch.chdir(project)
        assert UnifiedCLI().run(["check", "-e", "prdo"]) == 3
