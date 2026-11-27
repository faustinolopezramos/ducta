"""Which catalog entries an AI fix may rewrite.

AI adoption in pipeline configuration (2026-11-25).

A draft is judged by what ``ducta check`` would say, a fix may correct the
catalog entry of what its pipeline writes, the warnings a draft adds reach the
model, and ``ducta ai quality`` writes the checks where they already live.
"""

from ducta.ai.builder import fix, fix_scope
from tests.ai.config_draft_support import _project
from tests.ai.test_builder import FakeProvider

FIXED_ENTRY = (
    "```yaml catalog\nclean:\n  format: parquet\n  path: d/clean\n```\nThe path had a typo."
)


def test_a_fix_may_rewrite_the_entry_of_a_dataset_its_pipeline_writes(tmp_path):
    root = _project(tmp_path)
    assert fix_scope(root, "etl").datasets == frozenset({"clean"})
    provider = FakeProvider(FIXED_ENTRY)
    draft = fix(root, "etl", provider)
    assert draft.ok, draft.problems
    assert "Catalog entries this fix may change" in provider.calls[0][-1].content
    text = draft.files["catalog.yaml"]
    assert text.startswith("# hand-written\n")  # comments and layout kept
    assert "path: d/clean" in text and "${paths.nope}" not in text
    assert "raw: {format: csv, path: d/raw.csv}" in text
    assert draft.new_datasets == []


def test_a_fix_may_not_rewrite_an_entry_it_only_reads(tmp_path):
    root = _project(tmp_path)
    answer = "```yaml catalog\nraw: {format: csv, path: d/other.csv}\n```"
    draft = fix(root, "etl", FakeProvider(answer), max_attempts=1)
    assert not draft.ok
    assert any("do not redeclare: raw" in p["message"] for p in draft.problems)


def test_a_rewritten_entry_and_a_new_one_in_the_same_file_both_land(tmp_path):
    root = _project(tmp_path)
    answer = (
        "```yaml catalog\nclean:\n  format: parquet\n  path: d/clean\n"
        "spare: {format: parquet, path: d/spare}\n```"
    )
    draft = fix(root, "etl", FakeProvider(answer))
    text = draft.files["catalog.yaml"]
    assert "path: d/clean" in text and "spare:" in text and "${paths.nope}" not in text
    assert draft.new_datasets == ["spare"]
