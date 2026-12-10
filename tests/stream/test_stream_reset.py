"""``ducta stream reset``: what it removes per node, what it refuses, and the command.

A native file sink's ``_spark_metadata`` goes with the checkpoint: kept, Spark took
the new query's batches for ones already written and skipped them (proven on
Spark: tests/integration/test_streaming_config_guards_live.py).
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from ducta.stream.exceptions import StreamingConfigurationError
from ducta.stream.reset import apply_reset, live_runs, reset_targets


def _context(tmp_path, nodes):
    return SimpleNamespace(
        output_path=str(tmp_path),
        env="dev",
        global_config={"output_path": str(tmp_path)},
        pipelines_config={"p": {"type": "streaming", "nodes": nodes}},
        nodes_config={},
    )


def _nodes(tmp_path):
    return [
        {
            "name": "native",
            "input": {"format": "rate"},
            "output": {"format": "parquet", "path": str(tmp_path / "sink")},
        },
        {
            "name": "checked",
            "input": {"format": "rate"},
            "output": {"format": "parquet", "path": str(tmp_path / "checked")},
            "quarantine": {"reject_when": "value < 0"},
        },
    ]


def _checkpoint(path: Path) -> Path:
    for part in ("offsets", "commits"):
        (path / part).mkdir(parents=True)
    (path / "metadata").write_text('{"id": "q"}')
    return path


class TestTargets:
    def test_each_node_has_its_checkpoint_and_a_native_file_sink_its_log(self, tmp_path):
        targets = {t.node: t for t in reset_targets(_context(tmp_path, _nodes(tmp_path)), "p")}
        assert targets["native"].checkpoint.endswith("/dev/streaming_checkpoints/p/native")
        assert targets["native"].sink_log == f"{tmp_path / 'sink'}/_spark_metadata"
        # foreachBatch writes Ducta's own markers, but a log left by Spark's sink
        # before the node gained quarantine must go too: it hides the new files.
        assert targets["checked"].sink_log == f"{tmp_path / 'checked'}/_spark_metadata"

    def test_only_the_named_nodes_and_an_unknown_one_is_refused(self, tmp_path):
        context = _context(tmp_path, _nodes(tmp_path))
        assert [t.node for t in reset_targets(context, "p", ["checked"])] == ["checked"]
        with pytest.raises(StreamingConfigurationError, match="no stream node 'nope'"):
            reset_targets(context, "p", ["nope"])


class TestApply:
    def test_it_removes_the_checkpoint_and_the_log_and_keeps_the_data(self, tmp_path):
        (target,) = reset_targets(_context(tmp_path, _nodes(tmp_path)), "p", ["native"])
        _checkpoint(Path(target.checkpoint))
        log = Path(target.sink_log)
        log.mkdir(parents=True)
        (log / "0").write_text("v1")
        (log / "9.compact").write_text("v1")
        data = tmp_path / "sink" / "part-0.parquet"
        data.write_text("rows")

        result = apply_reset([target])
        assert result.ok and set(result.removed) == {target.checkpoint, target.sink_log}
        assert not Path(target.checkpoint).exists() and not log.exists() and data.exists()

    def test_a_folder_that_is_not_a_checkpoint_is_not_deleted(self, tmp_path):
        (target,) = reset_targets(_context(tmp_path, _nodes(tmp_path)), "p", ["native"])
        Path(target.checkpoint).mkdir(parents=True)
        (Path(target.checkpoint) / "important.csv").write_text("keep me")
        result = apply_reset([target])
        assert not result.ok and Path(target.checkpoint, "important.csv").exists()

    def test_nothing_there_is_nothing_to_do(self, tmp_path):
        (target,) = reset_targets(_context(tmp_path, _nodes(tmp_path)), "p", ["native"])
        result = apply_reset([target])
        assert result.ok and not result.removed and len(result.missing) == 2


class TestLiveRuns:
    def _journal(self, tmp_path, status, pid):
        run = tmp_path / "dev" / ".ducta" / "streams" / "p" / "r1"
        run.mkdir(parents=True)
        (run / "run.json").write_text(
            json.dumps(
                {
                    "run_id": "r1",
                    "status": status,
                    "pid": pid,
                    "host": socket.gethostname(),
                    "started_at": "2026-12-09T00:00:00",
                }
            )
        )

    def test_a_running_pipeline_is_reported(self, tmp_path):
        self._journal(tmp_path, "running", os.getpid())
        assert live_runs(_context(tmp_path, _nodes(tmp_path)), "p") == ["r1"]

    def test_a_finished_or_dead_run_is_not(self, tmp_path):
        self._journal(tmp_path, "running", 999_999_999)  # its process is gone
        assert live_runs(_context(tmp_path, _nodes(tmp_path)), "p") == []


class TestLeftoverSinkLog:
    """A node that now writes batch by batch refuses a folder Spark's own sink logged."""

    def _node(self, tmp_path, **extra):
        return {
            "name": "n",
            "input": {"format": "rate"},
            "output": {"format": "parquet", "path": str(tmp_path / "sink")},
            **extra,
        }

    def test_found_only_when_the_folder_has_the_log(self, tmp_path):
        from ducta.stream.micro_batch import leftover_sink_log

        node = self._node(tmp_path)
        assert leftover_sink_log(node) is None
        (tmp_path / "sink" / "_spark_metadata").mkdir(parents=True)
        assert leftover_sink_log(node) == str(tmp_path / "sink" / "_spark_metadata")

    def test_not_checked_for_delta_or_cloud_sinks(self, tmp_path):
        from ducta.stream.micro_batch import leftover_sink_log

        (tmp_path / "sink" / "_spark_metadata").mkdir(parents=True)
        delta = self._node(tmp_path)
        delta["output"]["format"] = "delta"
        assert leftover_sink_log(delta) is None
        cloud = self._node(tmp_path)
        cloud["output"]["path"] = "s3a://bucket/sink"
        assert leftover_sink_log(cloud) is None
