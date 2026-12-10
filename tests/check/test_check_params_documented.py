"""Every parameter a built-in check accepts is named in the docs.

18 parameters (``freshness.max_age_hours``, ``schema_drift.baseline_schema``…) were
accepted by the code and written nowhere; users found them only in editor completion.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ducta.check.params import CHECK_PARAMS

ROOT = Path(__file__).resolve().parents[2]
QUALITY_RST = (ROOT / "docs" / "quality.rst").read_text(encoding="utf-8")
SKILL_QUALITY = (
    ROOT / "src" / "ducta" / "console" / "skills" / "ducta" / "references" / "quality.md"
).read_text(encoding="utf-8")

PAIRS = [(check, param) for check, params in sorted(CHECK_PARAMS.items()) for param in params]


@pytest.mark.parametrize("check,param", PAIRS, ids=[f"{c}.{p}" for c, p in PAIRS])
def test_the_quality_guide_and_the_skill_name_the_parameter(check, param):
    assert f"``{check}``" in QUALITY_RST, f"docs/quality.rst does not name {check}"
    assert re.search(rf"``{param}\b", QUALITY_RST), f"docs/quality.rst: {check}.{param}"
    assert re.search(rf"`{param}\b", SKILL_QUALITY), f"skill quality.md: {check}.{param}"
