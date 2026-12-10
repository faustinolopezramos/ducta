"""The configuration guide lists every key each ``settings`` block accepts.

A key added to ``SETTINGS_BLOCK_KEYS`` (``mlops.required``, ``mlops.path``,
``quality.baseline_max_age_days``) was accepted by the schema while the guide's list
still said the block took only the older keys.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ducta.setting.project.schema import SETTINGS_BLOCK_KEYS

ROOT = Path(__file__).resolve().parents[2]
GUIDE = (ROOT / "docs" / "configuration.rst").read_text(encoding="utf-8")


def _bullet(block: str) -> str:
    """The guide's ``- ``<block>``: …`` item, up to the next item or blank line."""
    match = re.search(rf"^- ``{block}``: (.*?)(?=^- ``|^\s*$)", GUIDE, re.S | re.M)
    assert match, f"docs/configuration.rst has no '- ``{block}``:' item"
    return match.group(1)


# format_policy's item points at its table row ("the four keys above").
BLOCKS = sorted(b for b in SETTINGS_BLOCK_KEYS if b != "format_policy")


@pytest.mark.parametrize("block", BLOCKS)
def test_the_guide_lists_every_key_of_the_block(block):
    item = _bullet(block)
    missing = sorted(k for k in SETTINGS_BLOCK_KEYS[block] if f"``{k}``" not in item)
    assert not missing, f"settings.{block}: the guide's list lacks {missing}"


def test_format_policy_keys_are_in_the_guide():
    missing = sorted(k for k in SETTINGS_BLOCK_KEYS["format_policy"] if f"``{k}``" not in GUIDE)
    assert not missing, missing
