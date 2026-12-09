"""``on:`` in a project's YAML is the key "on", not the boolean YAML 1.1 makes of it.

``join`` and ``lookup`` steps are written ``{with: customers, on: {...}}``; read as
``True``, the step ran into "'on' ({left: right}) is a mapping".
"""

from __future__ import annotations

from ducta.core.stages.compile import validate_stages
from ducta.setting.project.files import load_yaml

STEPS = """
- lookup: {with: customers, on: {customer_id: id}, columns: [region]}
- join:
    with: customers
    on: {customer_id: id}
    how: inner
    columns: {region: other_region}
"""
INPUTS = {"orders": ["customer_id", "amount"], "customers": ["id", "region"]}


def test_an_unquoted_on_key_is_read_as_on():
    steps = load_yaml(STEPS)
    assert "on" in steps[0]["lookup"] and True not in steps[0]["lookup"]
    assert validate_stages(steps, INPUTS) == []


def test_only_the_plain_key_changes():
    data = load_yaml('{enabled: on, "on": 1, other: {On: 2}, flags: [on, off]}')
    assert data["enabled"] is True  # a value stays a boolean
    assert data["on"] == 1  # quoted: always was the text
    assert data["flags"] == [True, False]
    assert list(data["other"]) == ["On"]  # a key is its text, in every spelling


def test_every_spelling_of_on_as_a_key_is_text():
    data = load_yaml("{on: 1, x: {On: 2}, y: {ON: 3}, off: 4}")
    assert data == {"on": 1, "x": {"On": 2}, "y": {"ON": 3}, False: 4}


def test_a_merged_mapping_keeps_the_key_too():
    data = load_yaml("base: &b {on: 1}\nnode:\n  <<: *b\n  with: x\n")
    assert data["node"] == {"on": 1, "with": "x"}


def test_on_written_twice_is_still_refused():
    import pytest
    import yaml

    with pytest.raises(yaml.YAMLError, match="duplicate key 'on'"):
        load_yaml('{on: 1, "on": 2}')
