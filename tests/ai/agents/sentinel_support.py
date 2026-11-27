"""Helpers shared by the tests that came from one module: test_sentinel_incident_detection.py, test_sentinel_reruns.py."""

from __future__ import annotations

from typing import List

import pytest

from ducta.runs import certificates as run_certificates


@pytest.fixture
def certs(monkeypatch) -> List[tuple]:
    found: List[tuple] = []
    monkeypatch.setattr(
        run_certificates,
        "certificates",
        lambda root, env: iter([(e, c) for e, c in found if env is None or e == env]),
    )
    return found
