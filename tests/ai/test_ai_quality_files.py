"""`ducta ai quality` reads and writes the checks where they live.

AI adoption in pipeline configuration (2026-11-25).

A draft is judged by what ``ducta check`` would say, a fix may correct the
catalog entry of what its pipeline writes, the warnings a draft adds reach the
model, and ``ducta ai quality`` writes the checks where they already live.
"""

from pathlib import Path

import pytest

from tests.ai.config_draft_support import _clean
from tests.ai.test_builder import FakeProvider


def _with_quality_file(tmp_path: Path, per_node: bool = False) -> Path:
    root = _clean(tmp_path)
    folder = root / "quality" / "pipelines"
    if per_node:
        (folder / "etl").mkdir(parents=True)
        (folder / "etl" / "etl.clean.yaml").write_text(
            "quality:\n  checks:\n    row_count: {min: 1}\n"
        )
    else:
        folder.mkdir(parents=True)
        (folder / "etl.yaml").write_text(
            "# checks of etl\netl.clean:\n  quality:\n    checks:\n      row_count: {min: 1}\n"
        )
    return root


@pytest.mark.parametrize("per_node", [False, True])
def test_ai_quality_reads_the_checks_from_their_quality_file(tmp_path, per_node):
    from ducta.ai.proposals import quality_facts

    root = _with_quality_file(tmp_path, per_node)
    facts = quality_facts(root, "etl", "etl.clean")
    assert facts.current == {"checks": {"row_count": {"min": 1}}}
    assert facts.quality_rel.startswith("quality/pipelines/etl")


def test_ai_quality_writes_the_checks_back_to_their_file_and_validates(tmp_path):
    from ducta.ai.apply import unwritable
    from ducta.ai.proposals import propose_quality

    root = _with_quality_file(tmp_path)
    answer = "```yaml quality\nchecks:\n  row_count: {min: 2}\ngate: {max_errors: 0}\n```\n"
    draft = propose_quality(root, "etl", "etl.clean", FakeProvider(answer))
    assert draft.ok, draft.blocking
    assert set(draft.files) == {"quality/pipelines/etl.yaml"}
    text = draft.files["quality/pipelines/etl.yaml"]
    assert text.startswith("# checks of etl\n") and "row_count: {min: 2}" in text
    assert unwritable(root, draft) == []


def test_a_node_without_checks_gets_them_in_its_pipelines_quality_file(tmp_path):
    from ducta.ai.proposals import quality_home

    root = _with_quality_file(tmp_path)
    text = (root / "pipelines" / "etl.yaml").read_text()
    (root / "pipelines" / "etl.yaml").write_text(
        text + "  etl.copy:\n    run: src.m:clean\n    inputs: {orders: clean}\n"
        "    outputs: [copy]\n"
    )
    (root / "catalog.yaml").write_text(
        (root / "catalog.yaml").read_text() + "copy: {format: parquet, path: d/copy}\n"
    )
    assert quality_home(root, "etl", "etl.copy") == ("quality/pipelines/etl.yaml", ("etl.copy",))


def test_inline_checks_stay_inline(tmp_path):
    from ducta.ai.proposals import quality_home

    root = _clean(tmp_path)
    text = (root / "pipelines" / "etl.yaml").read_text()
    (root / "pipelines" / "etl.yaml").write_text(
        text + "    quality: {checks: {row_count: {min: 1}}}\n"
    )
    assert quality_home(root, "etl", "etl.clean") == ("pipelines/etl.yaml", ("nodes", "etl.clean"))
