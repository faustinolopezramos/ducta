"""``EnvironmentSnapshot``: what a run records about where it ran, and that it never fails.

The snapshot goes into certificates and MLOps runs; a machine without git, or a broken
package listing, must still give one (with the missing parts empty).
"""

from __future__ import annotations

import pytest

from ducta.mlrun import environment
from ducta.mlrun.environment import EnvironmentSnapshot, _capture_git_info, _hash_packages


def _git(answers):
    """A stand-in for ``_run_git_command`` answering by the git subcommand's last word."""

    def run(args, cwd=None):
        return answers.get(args[-1])

    return run


class TestGit:
    def test_commit_branch_and_a_clean_tree(self, monkeypatch):
        monkeypatch.setattr(
            environment, "_run_git_command", _git({"HEAD": "abc123", "--untracked-files=no": ""})
        )
        info = _capture_git_info()
        assert info == {"commit": "abc123", "branch": "abc123", "dirty": False}

    def test_a_modified_tracked_file_is_dirty(self, monkeypatch):
        answers = {"HEAD": "abc123", "--untracked-files=no": " M src/x.py"}
        monkeypatch.setattr(environment, "_run_git_command", _git(answers))
        assert _capture_git_info()["dirty"] is True

    def test_no_git_or_no_repository_gives_nothing(self, monkeypatch):
        monkeypatch.setattr(environment, "_run_git_command", lambda *a, **k: None)
        assert _capture_git_info() == {}

    def test_outside_a_repository_for_real(self, tmp_path):
        assert _capture_git_info(str(tmp_path)) == {}

    def test_a_git_that_crashes_gives_nothing(self, monkeypatch):
        def crash(*_a, **_k):
            raise OSError("broken git")

        monkeypatch.setattr(environment, "_run_git_command", crash)
        assert _capture_git_info() == {}


class TestPackages:
    def test_the_hash_ignores_order_and_follows_versions(self):
        a = _hash_packages({"pandas": "2.2", "numpy": "2.0"})
        assert a == _hash_packages({"numpy": "2.0", "pandas": "2.2"})
        assert a != _hash_packages({"numpy": "2.1", "pandas": "2.2"})
        assert len(a) == 64

    def test_no_packages_no_hash(self):
        assert _hash_packages({}) == ""

    def test_the_installed_packages_include_this_one_s_dependencies(self):
        packages = environment._capture_pip_packages()
        assert "pytest" in {name.lower() for name in packages}


class TestCapture:
    def test_without_packages_it_is_quick_and_has_no_hash(self):
        snap = EnvironmentSnapshot.capture(include_packages=False)
        assert snap.python_version and snap.ducta_version
        assert snap.pip_packages == {} and snap.env_hash == ""

    def test_with_packages_the_hash_matches_them(self, monkeypatch):
        monkeypatch.setattr(environment, "_capture_pip_packages", lambda: {"a": "1"})
        snap = EnvironmentSnapshot.capture()
        assert snap.env_hash == _hash_packages({"a": "1"})
        assert snap.to_dict()["pip_packages"] == {"a": "1"}

    @pytest.mark.parametrize("broken", ["_capture_git_info", "_capture_pip_packages"])
    def test_a_part_that_raises_is_left_empty(self, monkeypatch, broken):
        def crash(*_a, **_k):
            raise RuntimeError("boom")

        monkeypatch.setattr(environment, broken, crash)
        snap = EnvironmentSnapshot.capture()
        assert snap.python_version  # the rest is still there
        if broken == "_capture_git_info":
            assert snap.git_commit is None
        else:
            assert snap.pip_packages == {}

    def test_the_version_falls_back_to_the_package_attribute(self, monkeypatch):
        import importlib.metadata

        def missing(_name):
            raise importlib.metadata.PackageNotFoundError("ducta")

        monkeypatch.setattr(importlib.metadata, "version", missing)
        from ducta import __version__

        assert environment._get_ducta_version() == __version__
