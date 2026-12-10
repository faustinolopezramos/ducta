"""``StreamingPipelineManager.clear_pipeline_checkpoints``: what it deletes and what it keeps.

The refusals while a query runs are in test_stream_restarts.py and
test_query_stop_during_startup.py; these pin the deletion itself. A wrong delete loses a
stream's progress (it re-reads its source from the start), so each case checks the disk.
"""

from __future__ import annotations

import pytest

from ducta.stream.pipeline_manager import StreamingPipelineManager
from tests.stream.stream_config_support import NODE


def _manager(tmp_path, pipelines=None) -> StreamingPipelineManager:
    context = {"global_config": {}, "output_path": str(tmp_path), "env": "dev"}
    if pipelines is not None:
        context["pipelines_config"] = pipelines
    return StreamingPipelineManager(context)


@pytest.fixture
def make(tmp_path):
    made = []

    def build(pipelines=None):
        mgr = _manager(tmp_path, pipelines)
        made.append(mgr)
        return mgr

    yield build
    for mgr in made:
        mgr.shutdown()


def _checkpoint(root):
    """A directory as Spark leaves it: a query folder with its ``offsets``."""
    (root / "n" / "offsets").mkdir(parents=True)
    (root / "n" / "offsets" / "0").write_text("v1")
    return root


def _default_base(tmp_path):
    return tmp_path / "dev" / "streaming_checkpoints"


class TestDeletes:
    def test_the_pipeline_checkpoint_under_the_default_base_is_removed(self, make, tmp_path):
        target = _checkpoint(_default_base(tmp_path) / "p")
        sibling = _checkpoint(_default_base(tmp_path) / "other")

        result = make().clear_pipeline_checkpoints("p")

        assert result["status"] == "success"
        assert result["cleared"] == [str(target.resolve())]
        assert result["path"] == str(target.resolve())
        assert not target.exists()
        assert sibling.exists()  # another pipeline's progress is untouched

    def test_a_node_level_checkpoint_location_is_removed_too(self, make, tmp_path):
        own_base = tmp_path / "custom"
        own = _checkpoint(own_base / "p")
        node = {**NODE, "streaming": {"checkpoint_location": str(own_base)}}

        result = make({"p": {"type": "streaming", "nodes": [node]}}).clear_pipeline_checkpoints("p")

        assert result["status"] == "success"
        assert str(own.resolve()) in result["cleared"]
        assert not own.exists()

    def test_nothing_to_delete_is_a_success(self, make, tmp_path):
        result = make().clear_pipeline_checkpoints("p")

        assert result["status"] == "success"
        assert result["cleared"] == []
        assert "No checkpoint directory found" in result["message"]


class TestRefuses:
    def test_a_folder_that_is_not_a_checkpoint_is_kept(self, make, tmp_path):
        data = _default_base(tmp_path) / "p"
        data.mkdir(parents=True)
        (data / "orders.parquet").write_text("not a checkpoint")

        result = make().clear_pipeline_checkpoints("p")

        assert result["status"] == "error"
        assert "does not look like a checkpoint" in result["refused"][0]
        assert (data / "orders.parquet").exists()

    def test_a_cloud_checkpoint_is_listed_for_the_user_not_deleted(self, make):
        node = {**NODE, "streaming": {"checkpoint_location": "s3://bucket/cp"}}

        result = make({"p": {"type": "streaming", "nodes": [node]}}).clear_pipeline_checkpoints("p")

        assert result["manual"] == ["s3://bucket/cp/p"]
        assert result["status"] == "error"  # nothing local was cleared: the user must act

    def test_a_cloud_checkpoint_next_to_a_cleared_local_one_is_a_success_with_a_note(
        self, make, tmp_path
    ):
        local = _checkpoint(_default_base(tmp_path) / "p")
        node = {**NODE, "streaming": {"checkpoint_location": "s3://bucket/cp"}}

        result = make({"p": {"type": "streaming", "nodes": [node]}}).clear_pipeline_checkpoints("p")

        assert result["status"] == "success"
        assert not local.exists()
        assert "s3://bucket/cp/p" in result["message"]

    def test_no_base_at_all_is_an_error(self, make, monkeypatch):
        mgr = make()

        def no_base(_node):
            raise ValueError("no output_path")

        monkeypatch.setattr(mgr.query_manager, "_determine_checkpoint_base", no_base)

        result = mgr.clear_pipeline_checkpoints("p")

        assert result == {"status": "error", "message": "Could not determine checkpoint base"}

    def test_a_pipeline_name_cannot_climb_out_of_the_base(self, make, tmp_path):
        outside = _checkpoint(tmp_path / "dev" / "escape")

        result = make().clear_pipeline_checkpoints("../escape")

        assert outside.exists()
        for path in result.get("cleared", []):
            assert _default_base(tmp_path).resolve() in type(outside)(path).parents
