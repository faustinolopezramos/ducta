"""The Ducta agent skill (``src/ducta/skills/ducta``) stays valid and true.

An AI assistant follows the skill literally, so a command or flag it names that
no longer exists sends the assistant — and the user — down a dead end. These
tests hold the skill to the open Agent Skills format and to the real CLI.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

import pytest
import yaml

from ducta.console.commands import skill_cmds
from ducta.console.commands.skill_cmds import SkillCommands
from ducta.console.parser import UnifiedArgumentParser

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "src" / "ducta" / "skills" / "ducta"
DOCS = [SKILL / "SKILL.md", *sorted((SKILL / "references").glob("*.md"))]
#: Frontmatter fields the Agent Skills specification defines.
SPEC_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}


def _frontmatter() -> Tuple[Dict, str]:
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
    assert m, "SKILL.md must start with YAML frontmatter between --- lines"
    return yaml.safe_load(m.group(1)), m.group(2)


# ── the format ───────────────────────────────────────────────────────────────


def test_frontmatter_follows_the_agent_skills_spec():
    meta, body = _frontmatter()
    assert set(meta) <= SPEC_FIELDS, set(meta) - SPEC_FIELDS
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", meta["name"]) and len(meta["name"]) <= 64
    assert meta["name"] == SKILL.name
    assert 0 < len(meta["description"]) <= 1024
    assert 0 < len(meta.get("compatibility", "x")) <= 500
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in meta["metadata"].items())
    # Experimental and read differently by each agent: left out on purpose.
    assert "allowed-tools" not in meta


def test_skill_md_stays_small():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) < 500
    assert len(text) / 4 < 5000  # ~tokens


def test_skills_ref_validates_it_when_installed():
    tool = shutil.which("skills-ref")
    if not tool:
        pytest.skip("skills-ref is not installed")
    done = subprocess.run([tool, "validate", str(SKILL)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_text_names_no_single_agents_tools():
    """Portable wording: no tool names of one assistant."""
    for path in DOCS:
        text = path.read_text(encoding="utf-8")
        for word in ("Bash tool", "Read tool", "Edit tool", "TodoWrite", "subagent"):
            assert word not in text, f"{path.name} mentions {word!r}"


# ── links ────────────────────────────────────────────────────────────────────


def _slug(heading: str) -> str:
    """GitHub's anchor for a heading."""
    text = re.sub(r"[`*_]", "", heading.strip().lower())
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s", "-", text)


def _anchors(path: Path) -> set:
    return {
        _slug(m.group(1))
        for m in re.finditer(r"^#{1,6}\s+(.+)$", path.read_text(encoding="utf-8"), re.MULTILINE)
    }


@pytest.mark.parametrize("path", DOCS, ids=lambda p: p.name)
def test_every_relative_link_resolves(path):
    text = path.read_text(encoding="utf-8")
    for target, anchor in re.findall(r"\]\(([^)#\s]*)(#[^)\s]*)?\)", text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        dest = (path.parent / target).resolve() if target else path
        assert dest.is_file(), f"{path.name}: link to missing {target}"
        if path.name == "SKILL.md" and target:
            # One level deep from SKILL.md, as the spec recommends.
            assert len(Path(target).parts) <= 2, target
        if anchor and dest.suffix == ".md":
            assert anchor[1:] in _anchors(dest), f"{path.name}: no heading for {target}{anchor}"


# ── commands and flags exist ─────────────────────────────────────────────────
# One checker for every document: scripts/check_cli_docs.py (the docs, the READMEs
# and this skill). Loaded from the script so the test and the tool cannot drift.


def _cli_docs():
    spec = importlib.util.spec_from_file_location(
        "check_cli_docs", REPO / "scripts" / "check_cli_docs.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CLI_DOCS = _cli_docs()


@pytest.mark.parametrize("path", [p for p in DOCS if p.name != "cli.md"], ids=lambda p: p.name)
def test_every_command_and_flag_exists(path):
    text = path.read_text(encoding="utf-8")
    problems = [p for command in CLI_DOCS.commands(text) for p in CLI_DOCS.check(command)]
    assert not problems, "\n".join(problems)


def test_every_command_in_the_docs_and_readmes_exists():
    checked, problems = CLI_DOCS.problems(REPO)
    assert checked > 300, "the checker found almost no commands: is its extraction broken?"
    assert not problems, "run: python scripts/check_cli_docs.py\n" + "\n".join(problems)


def test_the_checker_catches_a_wrong_flag_and_a_wrong_subcommand():
    check = CLI_DOCS.check
    assert check("ducta config validate --env dev --output-format json") == []
    assert check("ducta config validat --env dev")
    assert check("ducta start --pipeline etl --date 2026-01-01")
    assert check("ducta config show [--engine | --ml | --quality]") == []
    assert check("ducta config show [--engine | --mll]")
    # A pipe starts another command; `-` is stdin, not an option.
    assert [
        p
        for c in CLI_DOCS.commands(
            "```bash\nducta start -p etl 2>&1 | ducta ai explain --error-file -\n```"
        )
        for p in CLI_DOCS.check(c)
    ] == []


def test_rst_code_blocks_and_inline_literals_are_read():
    text = ".. code-block:: bash\n\n   ducta start --nope\n\nSee ``ducta check --zzz``.\n"
    found = list(CLI_DOCS.commands(text, rst=True))
    assert found == ["ducta start --nope", "ducta check --zzz"]


def test_cli_reference_is_up_to_date():
    spec = importlib.util.spec_from_file_location(
        "gen_skill_cli_reference", REPO / "scripts" / "gen_skill_cli_reference.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    current = (SKILL / "references" / "cli.md").read_text(encoding="utf-8")
    assert current == module.render(), "run: python scripts/gen_skill_cli_reference.py"


# ── the example project and the version ──────────────────────────────────────


def test_the_example_project_validates_in_every_environment():
    from ducta.setting.project.loader import validate_project

    root = SKILL / "assets" / "examples" / "sales"
    project = validate_project(root)
    for env in project.project.environments:
        validate_project(root, env)


def test_the_example_projects_code_matches_its_nodes():
    pytest.importorskip("ruamel.yaml")  # the project store reads YAML with it
    from ducta.project_store.draft_validation import code_problems
    from ducta.project_store.store import V2ProjectStore

    store = V2ProjectStore.detect(SKILL / "assets" / "examples" / "sales")
    assert [p.message for p in code_problems(store)] == []


def test_the_skill_describes_this_ducta_version():
    import tomllib

    version = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["poetry"]["version"]
    meta, _ = _frontmatter()
    assert version.startswith(meta["metadata"]["ducta-version"] + ".")


def test_check_env_runs_on_the_standard_library_alone():
    script = SKILL / "scripts" / "check_env.py"
    example = SKILL / "assets" / "examples" / "sales"
    done = subprocess.run(
        [sys.executable, "-I", str(script), "--project", str(example)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert {"python", "ducta", "extras", "java", "project_root", "warnings", "ok"} <= set(report)
    assert report["project_root"] == str(example.resolve())
    assert report["ducta"]["skill_expects"] == _frontmatter()[0]["metadata"]["ducta-version"]


# ── ducta skill install / export ─────────────────────────────────────────────


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ducta.yaml").write_text("version: 2\nproject: p\npaths: {input: d, output: d}\n")
    monkeypatch.chdir(root)
    return root


def _run(*argv: str) -> int:
    args = UnifiedArgumentParser.create().parse_args(["skill", *argv])
    return SkillCommands.handle(args)


def test_install_defaults_to_the_shared_folder_and_claudes(project):
    assert _run("install") == 0
    for folder in (".agents/skills/ducta", ".claude/skills/ducta"):
        assert (project / folder / "SKILL.md").is_file()
        assert (project / folder / "references" / "cli.md").is_file()
        assert not list((project / folder).rglob("__pycache__"))
    # Again: nothing to do.
    assert _run("install") == 0


@pytest.mark.parametrize(
    "target, folder",
    [("copilot", ".github/skills"), ("gemini", ".gemini/skills"), ("codex", ".agents/skills")],
)
def test_install_for_one_assistant(project, target, folder):
    assert _run("install", "--target", target) == 0
    assert (project / folder / "ducta" / "SKILL.md").is_file()


def test_install_globally_goes_to_the_home_folder(project):
    assert _run("install", "--global", "--target", "claude") == 0
    assert (Path.home() / ".claude" / "skills" / "ducta" / "SKILL.md").is_file()
    assert not (project / ".claude").exists()


def test_another_version_needs_force_and_a_foreign_folder_is_never_replaced(project):
    assert _run("install", "--target", "agents") == 0
    installed = project / ".agents" / "skills" / "ducta" / "SKILL.md"
    shipped = f'skill-version: "{skill_cmds.skill_version(skill_cmds.skill_source())}"'
    installed.write_text(installed.read_text().replace(shipped, 'skill-version: "0.9"'))
    assert _run("install", "--target", "agents") != 0
    assert _run("install", "--target", "agents", "--force") == 0
    assert shipped in installed.read_text()

    other = project / ".claude" / "skills" / "ducta"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: somebody-else\n---\n")
    assert _run("install", "--target", "claude", "--force") != 0
    assert "somebody-else" in (other / "SKILL.md").read_text()


def test_agents_md_block_is_added_once_and_the_rest_kept(project):
    (project / "AGENTS.md").write_text("# House rules\n\nUse tabs.\n")
    assert _run("install", "--target", "agents", "--agents-md") == 0
    assert _run("install", "--target", "agents", "--agents-md") == 0
    text = (project / "AGENTS.md").read_text()
    assert text.startswith("# House rules") and "Use tabs." in text
    assert text.count("<!-- ducta-skill:start -->") == 1
    assert ".agents/skills/ducta/SKILL.md" in text


def test_install_from_a_subfolder_goes_next_to_ducta_yaml(project, monkeypatch):
    (project / "pipelines").mkdir()
    monkeypatch.chdir(project / "pipelines")
    assert _run("install", "--target", "claude") == 0
    assert (project / ".claude" / "skills" / "ducta" / "SKILL.md").is_file()
    assert not (project / "pipelines" / ".claude").exists()


def test_install_outside_a_project_warns(tmp_path, monkeypatch, capsys):
    from loguru import logger

    lines: list = []
    sink = logger.add(lines.append, level="WARNING")
    logger.enable("ducta")  # the library is silent until the CLI turns it on
    try:
        monkeypatch.chdir(tmp_path)
        assert _run("install", "--target", "claude") == 0
    finally:
        logger.disable("ducta")
        logger.remove(sink)
    assert any("No ducta.yaml" in str(m) for m in lines)
    assert "Commit these folders" not in capsys.readouterr().out


def test_install_into_a_file_is_refused_in_words(project):
    (project / "afile").write_text("")
    assert _run("install", "--path", str(project / "afile")) != 0


def test_agents_md_points_to_the_shared_copy(project, capsys):
    assert _run("install", "--target", "gemini", "--target", "agents", "--agents-md") == 0
    assert ".agents/skills/ducta/SKILL.md" in (project / "AGENTS.md").read_text()
    assert "Restart your assistant" in capsys.readouterr().out


def test_export_zips_the_skill_folder(tmp_path):
    out = skill_cmds.export_zip(tmp_path / "ducta-skill.zip")
    names = zipfile.ZipFile(out).namelist()
    assert "ducta/SKILL.md" in names
    assert any(n.startswith("ducta/references/") for n in names)
    assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)


def test_the_eval_cases_are_well_formed():
    cases = yaml.safe_load((Path(__file__).parent / "evals" / "cases.yaml").read_text())["cases"]
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)) >= 20
    for case in cases:
        assert {"id", "area", "start", "prompt", "expect", "never"} <= set(case), case["id"]


# ── Ducta's agents as subagents ─────────────────────────────────────────────


@pytest.mark.parametrize("path", skill_cmds.agent_sources(), ids=lambda p: p.stem)
def test_agent_definitions_are_valid_subagents(path):
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    meta = yaml.safe_load(text.split("---\n")[1])
    assert meta["name"] == path.stem and len(meta["description"]) > 80
    assert meta["model"] == "inherit"
    assert skill_cmds.agent_version(path)
    tools = {t.strip() for t in meta["tools"].split(",")}
    if path.stem == "ducta-sentinel":
        assert not tools & {"Edit", "Write"}  # Sentinel never writes project files
    problems = [p for command in CLI_DOCS.commands(text) for p in CLI_DOCS.check(command)]
    assert not problems, "\n".join(problems)


def test_install_agents_puts_them_where_claude_code_reads_them(project):
    assert _run("install", "--target", "claude", "--agents") == 0
    folder = project / ".claude" / "agents"
    assert sorted(p.name for p in folder.glob("*.md")) == [
        "ducta-architect.md",
        "ducta-sentinel.md",
    ]
    assert _run("install", "--target", "claude", "--agents") == 0  # already there: fine
    mine = folder / "ducta-architect.md"
    mine.write_text("my own agent\n")
    assert _run("install", "--target", "claude", "--agents") != 0
    assert mine.read_text() == "my own agent\n"  # never replaced


def test_a_failed_copy_leaves_the_installed_skill_in_place(project, monkeypatch):
    assert _run("install", "--target", "agents") == 0
    dest = project / ".agents" / "skills" / "ducta"
    before = (dest / "SKILL.md").read_text()

    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(skill_cmds.shutil, "copytree", broken)
    assert _run("install", "--target", "agents", "--force") != 0
    assert (dest / "SKILL.md").read_text() == before
    assert sorted(p.name for p in dest.parent.iterdir()) == ["ducta"]


# ── review 2026-11-12 ────────────────────────────────────────────────────────


def _check_env_module():
    spec = importlib.util.spec_from_file_location("check_env", SKILL / "scripts" / "check_env.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", ["ducta.yaml", "ducta.yml", "ducta.toml", "ducta.json"])
def test_check_env_finds_a_project_in_any_format(tmp_path, name):
    """It looked for ducta.yaml only: `ducta init --format toml|json` had no project_root."""
    (tmp_path / name).write_text("")
    inner = tmp_path / "pipelines"
    inner.mkdir()
    assert _check_env_module()._project(inner) == str(tmp_path)


def test_check_env_knows_the_project_suffixes_ducta_reads():
    from ducta.setting.project.files import SUFFIXES

    assert tuple(_check_env_module().PROJECT_SUFFIXES) == tuple(SUFFIXES)


def test_check_env_covers_every_extra():
    """Each extra of pyproject.toml (but `all`) is reported, so a missing one is visible."""
    import tomllib

    extras = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["poetry"]["extras"]
    assert set(_check_env_module().EXTRAS) == set(extras) - {"all"}


def test_skill_md_names_every_exit_code():
    from ducta.console.core import ExitCode

    _, body = _frontmatter()
    line = body[body.index("Read the exit code") :].split("See [execution]")[0]
    named = {int(n) for n in re.findall(r"\b(\d) ", line)}
    assert named == {code.value for code in ExitCode}
