"""`stream plan` on a hybrid pipeline plans only its stream nodes.

The stream's second step (2026-11-16 review), on fakes without a JVM.

F1 automatic restarts, F2 stateful/source metrics, F3 sink compatibility and the
plan's state warning, F4 the sources Spark really reads. The same on a real Spark
session: tests/integration/test_streaming_review_2026_11_16_live.py.
"""

from __future__ import annotations

from types import SimpleNamespace

from ducta.stream.plan import plan_pipeline
from tests.stream.stream_restart_support import _node


class TestPlanOfAHybridPipeline:
    """`stream plan` on a `type: hybrid` pipeline planned its batch nodes as streams
    (8 errors on the demo: no input format, transform not registered)."""

    def _plan(self, nodes):
        context = SimpleNamespace(
            global_config={"output_path": "/tmp/x"}, output_path="/tmp/x", env="dev"
        )
        return plan_pipeline(context, "h", {"type": "hybrid", "nodes": nodes})

    def test_batch_nodes_are_not_planned_as_streams(self):
        batch = {"name": "clean", "function": {"key": "c"}, "input": {"customers": "bronze.c"}}
        stream = _node("parquet", name="agg", dependencies=["clean"])
        plan = self._plan([batch, stream])
        assert [n.name for n in plan.nodes] == ["agg"]
        assert plan.batch_phase == ["clean"]
        assert not plan.errors, plan.errors

    def test_a_hybrid_pipeline_with_no_stream_node_is_an_error(self):
        batch = {"name": "clean", "function": {"key": "c"}, "input": {"customers": "bronze.c"}}
        assert any("no streaming nodes" in e for e in self._plan([batch]).errors)

    def test_the_enum_type_is_recognised(self):
        from ducta.stream.constants import PipelineType

        context = SimpleNamespace(
            global_config={"output_path": "/tmp/x"}, output_path="/tmp/x", env="dev"
        )
        batch = {"name": "clean", "function": {"key": "c"}, "input": {"customers": "bronze.c"}}
        plan = plan_pipeline(
            context, "h", {"type": PipelineType.HYBRID, "nodes": [batch, _node("parquet")]}
        )
        assert plan.batch_phase == ["clean"]
