"""One version and one documentation home, everywhere a user reads them.

`test_server_split.py` checks that both pyprojects and the web app agree on the
version. This file covers the places people read before they install: the
CHANGELOG, the README (which is also the PyPI page) and the documentation links
in the package metadata. A release that forgets one of them is what makes a
project look abandoned — 0.4.0 was prepared with a README still saying 0.3.0.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DOCS_HOME = "https://ducta.readthedocs.io/en/stable/"


def _version() -> str:
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return data["tool"]["poetry"]["version"]


def test_the_changelog_has_an_entry_and_a_link_for_this_version():
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    version = _version()
    assert re.search(
        rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", changelog, re.M
    ), f"CHANGELOG.md has no '## [{version}] - YYYY-MM-DD' section"
    assert re.search(
        rf"^\[{re.escape(version)}\]: https://", changelog, re.M
    ), f"CHANGELOG.md has no '[{version}]: <compare link>' at the bottom"
    first = re.search(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M)
    assert (
        first and first.group(1) == version
    ), f"the newest CHANGELOG release is {first and first.group(1)}, pyproject says {version}"


def _minor() -> str:
    """``0.4`` for ``0.4.2``: a patch release need not rewrite the README."""
    return ".".join(_version().split(".")[:2])


def test_the_readme_example_certificate_matches_this_release():
    from ducta.core.certificate import SCHEMA_VERSION

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert re.search(rf'"ducta_version": "{re.escape(_minor())}\.\d+"', readme)
    assert f'"schema_version": "{SCHEMA_VERSION}"' in readme


def test_the_readme_does_not_hard_code_another_release_as_current():
    """Past releases may be named (the roadmap's 'Shipped in'); the status line may not."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert not re.search(r"alpha \(`\d+\.\d+\.\d+`\)", readme)
    assert re.search(rf"\*\*Shipped in `{re.escape(_minor())}\.\d+`\*\*", readme)


def test_every_package_points_at_one_documentation_home():
    for pyproject in (REPO / "pyproject.toml", REPO / "server" / "pyproject.toml"):
        meta = tomllib.loads(pyproject.read_text(encoding="utf-8"))["tool"]["poetry"]
        assert meta["documentation"] == DOCS_HOME, pyproject
    for readme in (REPO / "README.md", REPO / "server" / "README.md"):
        text = readme.read_text(encoding="utf-8")
        assert DOCS_HOME in text, readme
        # The .rst sources on GitHub render without the theme, cross-references or
        # the version banner: readers must land on the built docs.
        assert "/blob/main/docs/" not in text and "/tree/main/docs" not in text, readme


def test_the_web_app_lock_carries_the_same_version():
    lock = json.loads((REPO / "server" / "ui" / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["version"] == lock["packages"][""]["version"] == _version()
