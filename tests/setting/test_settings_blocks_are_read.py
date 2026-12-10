"""The keys each ``settings`` block accepts are exactly the keys the engine reads.

A block used to accept any key (``mlflow.tracking_urii``) and ignore it. The loader now
accepts only ``SETTINGS_BLOCK_KEYS``; this keeps that table honest in both directions:
every key in it is read where the comment says, and every key those readers take from
the block is in it — so a key the engine starts reading cannot be refused, and a key it
stops reading cannot linger as a no-op.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from ducta.setting.project.loader import ProjectConfigError, validate_project
from ducta.setting.project.schema import SETTINGS_BLOCK_KEYS

SRC = Path(__file__).resolve().parents[2]

#: block → (the files that read it, patterns whose group is a key read from it)
READERS: Dict[str, Tuple[List[str], List[str]]] = {
    "mlops": (
        [
            "src/ducta/core/settings.py",
            "src/ducta/core/mlops_auto_config.py",
            "src/ducta/mlrun/model_registry.py",
            "src/ducta/console/mlops_commands.py",
            "src/ducta/setting/project/compiler.py",
        ],
        [
            r'mlops(?:_section|_cfg)?\.get\("(\w+)"',
            r'mlops\.get\("(\w+)"\)',
            r'_project_mlops_settings\(env\) or \{\}\)\.get\("(\w+)"',
        ],
    ),
    "mlflow": (
        ["src/ducta/core/settings.py", "src/ducta/mlrun/mlflow.py", "src/ducta/mlrun/serving.py"],
        [
            r'mlflow_(?:section|config)\.get\("(\w+)"',
            r'\bcfg\.get\("(\w+)"',
            r'config_dict\.get\("(\w+)"',  # MLflowConfig.from_dict
        ],
    ),
    "run_lock": (["src/ducta/core/settings.py"], [r'run_lock_section\.get\("(\w+)"']),
    "chain": (["src/ducta/core/settings.py"], [r'chain_section\.get\("(\w+)"']),
    "ingestion": (
        [
            "src/ducta/core/execution/ingestion.py",
            "src/ducta/setting/contexts.py",
            "src/ducta/setting/connections.py",
        ],
        [r'ingestion\.get\("(\w+)"', r'"ingestion"\) or \{\}\)\.get\("(\w+)"'],
    ),
    "format_policy": (["src/ducta/setting/validators.py"], [r'overrides\.get\(\s*"(\w+)"']),
    "quality": (
        [
            "src/ducta/core/execution/quality.py",
            "src/ducta/core/executors/base.py",
            "src/ducta/check/profiles.py",
            "src/ducta/core/certificate.py",
            "src/ducta/check/baseline.py",
        ],
        [
            r'(?:settings\.quality|quality_cfg|global_quality|\bquality)\s*(?:or \{\}\)?)?\.get\("(\w+)"',
        ],
    ),
}


def _read(block: str) -> set:
    files, patterns = READERS[block]
    found: set = set()
    for rel in files:
        text = (SRC / rel).read_text(encoding="utf-8")
        for pattern in patterns:
            found.update(re.findall(pattern, text))
    return found


@pytest.mark.parametrize("block", sorted(SETTINGS_BLOCK_KEYS))
def test_every_accepted_key_is_read(block):
    files, _ = READERS[block]
    text = "\n".join((SRC / rel).read_text(encoding="utf-8") for rel in files)
    unread = {key for key in SETTINGS_BLOCK_KEYS[block] if f'"{key}"' not in text}
    assert not unread, f"settings.{block} accepts {sorted(unread)}, which nothing in {files} reads"


@pytest.mark.parametrize("block", sorted(SETTINGS_BLOCK_KEYS))
def test_every_key_the_engine_reads_is_accepted(block):
    read = _read(block)
    assert read, f"the patterns for settings.{block} stopped matching — update this test"
    assert read <= SETTINGS_BLOCK_KEYS[block], (
        f"the engine reads settings.{block}.{sorted(read - SETTINGS_BLOCK_KEYS[block])}, "
        "which ducta.yaml would refuse: add it to SETTINGS_BLOCK_KEYS"
    )


def _project(tmp_path: Path, settings: str) -> Path:
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "ducta.yaml").write_text(
        f"version: 2\nproject: p\npaths: {{input: d, output: o}}\nsettings:\n{settings}"
    )
    (tmp_path / "catalog.yaml").write_text("raw: {format: csv, path: x.csv}\n")
    return tmp_path


@pytest.mark.parametrize(
    "settings, message",
    [
        ("  mlflow: {tracking_urii: http://x}\n", "did you mean 'tracking_uri'?"),
        ("  run_lock: {ttl: 5}\n", "it reads only backend, dir, enabled"),
        ("  chain: {reuse_materialised: true}\n", "did you mean 'reuse_materialized'?"),
        ("  quality: {profils: {}}\n", "did you mean 'profiles'?"),
        ("  mlflow: {required: true, experiment: x}\n", "did you mean 'experiment_name'?"),
        ("  ml_info: {stage: training}\n", "settings.ml_info is set by Ducta"),
    ],
)
def test_a_key_nothing_reads_is_an_error_with_the_line(tmp_path, settings, message):
    with pytest.raises(ProjectConfigError) as e:
        validate_project(_project(tmp_path, settings))
    problems = " | ".join(e.value.problems)
    assert message in problems and "ducta.yaml:" in problems, problems


def test_the_keys_it_reads_load(tmp_path):
    validate_project(
        _project(
            tmp_path,
            "  mlflow: {enabled: true, tracking_uri: http://x, tags: {team: a}}\n"
            "  run_lock: {enabled: true, ttl_seconds: 60, on_conflict: wait}\n"
            "  chain: {reuse_materialized: true, on_gate_blocked: stop}\n"
            "  ingestion: {sources_path: sources.yaml}\n",
        )
    )
