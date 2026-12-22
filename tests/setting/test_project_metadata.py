"""Recognised `metadata` keys: checked when present, free-form otherwise."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from ducta.setting.project.loader import validate_project
from ducta.setting.project.schema import CatalogEntry, PipelineFile, check_metadata

DEMOS = Path.home() / "Desktop" / "demo_ducta" / "projects"


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"owner": "data-team", "tags": ["silver"], "sla": "daily 06:00"},
        {"sla": "6h", "pii": ["email"], "criticality": "high", "docs": "https://x.io/a"},
        {"sla": "hourly", "anything": {"else": 1}},
    ],
)
def test_valid_metadata(meta):
    assert check_metadata(meta) == meta


@pytest.mark.parametrize(
    "meta, needle",
    [
        ({"owner": ""}, "owner"),
        ({"tags": "silver"}, "tags"),
        ({"pii": [1]}, "pii"),
        ({"sla": "whenever"}, "sla"),
        ({"criticality": "urgent"}, "criticality"),
        ({"docs": "not a url"}, "docs"),
    ],
)
def test_invalid_metadata(meta, needle):
    with pytest.raises(ValueError, match=needle):
        check_metadata(meta)


def test_pipeline_node_and_dataset_all_check_it():
    with pytest.raises(ValidationError, match="criticality"):
        PipelineFile.model_validate({"metadata": {"criticality": "x"}})
    with pytest.raises(ValidationError, match="sla"):
        PipelineFile.model_validate({"nodes": {"a": {"run": "m:f", "metadata": {"sla": "soon"}}}})
    with pytest.raises(ValidationError, match="pii"):
        CatalogEntry.model_validate({"format": "parquet", "metadata": {"pii": "email"}})
    entry = CatalogEntry.model_validate({"format": "parquet", "metadata": {"pii": ["email"]}})
    assert entry.metadata == {"pii": ["email"]}


@pytest.mark.skipif(not DEMOS.is_dir(), reason="demo_ducta projects not on this machine")
@pytest.mark.parametrize("name", ["batch", "streaming", "hybrid"])
def test_the_demo_projects_still_validate(name):
    validate_project(DEMOS / name)


def test_the_platform_sections_are_kept_and_not_interpreted():
    """``server:`` is the platform's (ducta-server validates it): the engine keeps it as
    written, whatever it says."""
    from ducta.setting.project.schema import ProjectFile

    base = {"version": 2, "project": "p", "paths": {"input": "d", "output": "d"}}
    section = {"alerts": [{"when": ["failure"]}], "ai": {"remote": False}, "anything": 1}
    assert ProjectFile.model_validate({**base, "server": section}).server == section


@pytest.mark.parametrize(
    "written, moved",
    [
        ("alerts: []", "server.alerts"),
        ("sentinel: {}", "server.sentinel"),
        ("ai: {remote: false}", "server.ai"),
        ("governance: {protected_environments: [prod]}", "server.protected_environments"),
    ],
)
def test_a_platform_key_at_the_root_says_where_it_moved(tmp_path, written, moved):
    from ducta import ProjectConfigError

    (tmp_path / "ducta.yaml").write_text(
        f"version: 2\nproject: p\npaths: {{input: d, output: d}}\n{written}\n"
    )
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "pipelines" / "p.yaml").write_text("nodes:\n  n:\n    run: src.m:f\n")
    with pytest.raises(ProjectConfigError) as e:
        validate_project(tmp_path)
    assert any("moved under `server:`" in p and moved in p for p in e.value.problems)
