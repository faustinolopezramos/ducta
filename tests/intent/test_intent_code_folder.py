"""Where an intent's module goes: the folder the project's code is in.

AI adoption review (2026-11-26): what a streaming intent promises, where its code goes,
how its proof fails, and the end of the old ``ai new`` drafts.
"""

from __future__ import annotations

from pathlib import Path

from ducta.project_store.code_index import code_folder


def _streaming_only(root: Path) -> Path:
    """A project whose only code is a stream transform in pipelines/."""
    (root / "pipelines").mkdir(parents=True)
    (root / "pipelines" / "transforms.py").write_text("", encoding="utf-8")
    (root / "pipelines" / "events.yaml").write_text(
        "type: streaming\nnodes:\n  clean:\n    kind: stream\n    stream:\n"
        "      transform:\n        key: clean\n        module: pipelines.transforms\n",
        encoding="utf-8",
    )
    return root


def test_the_code_folder_counts_stream_transforms(tmp_path):
    assert code_folder(_streaming_only(tmp_path)) == "pipelines"


def test_a_flow_style_transform_counts_too(tmp_path):
    root = _streaming_only(tmp_path)
    (root / "pipelines" / "events.yaml").write_text(
        "nodes:\n  clean:\n    stream: {transform: {key: clean, module: pipelines.transforms}}\n",
        encoding="utf-8",
    )
    assert code_folder(root) == "pipelines"


def test_a_project_with_no_code_still_gets_src(tmp_path):
    (tmp_path / "pipelines").mkdir()
    assert code_folder(tmp_path) == "src"
