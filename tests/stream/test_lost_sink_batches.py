"""A file sink skips the batch ids its ``_spark_metadata`` lists: a stream whose
checkpoint starts again from 0 over such a sink lost its new rows and ended as a success
(review of 2026-12-12, found on the renamed checkpoint of hybrid pipelines)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ducta.stream.checkpoints import CheckpointManager
from ducta.stream.micro_batch import skipped_batches_problem
from ducta.stream.plan import plan_pipeline
from ducta.stream.reset import apply_reset, reset_targets


def _context(tmp_path, kind="hybrid"):
    node = {
        "name": "n",
        "input": {"format": "rate"},
        "output": {"format": "parquet", "path": str(tmp_path / "sink")},
    }
    return SimpleNamespace(
        output_path=str(tmp_path),
        env="dev",
        global_config={"output_path": str(tmp_path)},
        pipelines_config={"p": {"type": kind, "nodes": [node]}},
        nodes_config={},
    )


def _batch(folder, *parts):
    target = folder.joinpath(*parts)
    target.mkdir(parents=True, exist_ok=True)
    (target / "0").write_text("v1")


def _locate(context):
    return CheckpointManager(context).get_checkpoint_location(None, "p", "n")


@pytest.mark.parametrize("kind, used", [("hybrid", "p__streaming"), ("streaming", "p")])
def test_only_a_hybrid_pipeline_resumes_from_its_old_checkpoint(tmp_path, kind, used):
    base = tmp_path / "dev" / "streaming_checkpoints"
    _batch(base, "p__streaming", "n", "offsets")
    assert _locate(_context(tmp_path, kind)) == str(base / used / "n")


def test_the_new_checkpoint_wins_once_it_has_batches(tmp_path):
    base = tmp_path / "dev" / "streaming_checkpoints"
    _batch(base, "p__streaming", "n", "offsets")
    _batch(base, "p", "n", "offsets")
    assert _locate(_context(tmp_path)) == str(base / "p" / "n")


def test_reset_removes_the_old_checkpoint_it_would_resume_from(tmp_path):
    context = _context(tmp_path)
    old = tmp_path / "dev" / "streaming_checkpoints" / "p__streaming" / "n"
    _batch(old, "offsets")
    assert str(old) in apply_reset(reset_targets(context, "p")).removed
    assert _locate(context).endswith("/p/n")


def test_a_fresh_checkpoint_over_a_written_sink_is_a_plan_error(tmp_path):
    context = _context(tmp_path, "streaming")
    assert not plan_pipeline(context, "p").errors
    _batch(tmp_path, "sink", "_spark_metadata")
    (error,) = plan_pipeline(context, "p").errors
    assert "lose their rows" in error and "ducta stream reset -p p --node n" in error
    _batch(tmp_path / "dev" / "streaming_checkpoints", "p", "n", "offsets")
    assert not plan_pipeline(context, "p").errors


def test_a_cloud_folder_that_cannot_be_listed_is_not_a_problem():
    node = {"name": "n", "output": {"format": "parquet", "path": "s3://b/sink"}}
    assert skipped_batches_problem(node, "s3://b/ckpt/p/n", "p") is None
