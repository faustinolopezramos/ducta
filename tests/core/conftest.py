"""Fixtures for the engine tests in tests/core."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _run_in_tmp(tmp_path, monkeypatch):
    # An engine built on FakeContext has no output path (or a relative one): its run
    # locks and chain state land under the working directory, which would be the
    # repository. Each test gets its own; a test that needs another folder chdirs there.
    monkeypatch.chdir(tmp_path)
