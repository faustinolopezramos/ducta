"""`run: module:function` on a stream node (UX/DX review 2026-12-17, point 11).

A stream node named a registered transform (`transform: {key, module}`) and needed a
`register_transforms` in the module plus `streaming_transform_modules` in settings,
where a batch node says `run: module:function`. Both forms work; `run` needs nothing
registered.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ducta.setting.project.decompile import decompile_node
from ducta.setting.project.schema import StreamNode
from ducta.stream.query_manager import TransformationRegistry, register_entry_point


def _node(**kw):
    stream = {"input": "bronze.raw", "output": "silver.clean", **kw.pop("stream", {})}
    return StreamNode.model_validate({"kind": "stream", "stream": stream, **kw})


class TestSchema:
    def test_run_and_params(self):
        node = _node(run="pipelines.t:clean", stream={"params": {"min": 1}})
        assert (node.run, node.stream.params) == ("pipelines.t:clean", {"min": 1})

    @pytest.mark.parametrize(
        "kw, words",
        [
            ({"run": "nocolon"}, "module:function"),
            ({"run": "a:b", "stream": {"transform": "k"}}, "not both"),
            ({"stream": {"params": {"a": 1}}}, "stream.params go to the node's 'run'"),
            ({"stream": {"lookups": {"p": "silver.p"}}}, "need a transform"),
        ],
    )
    def test_what_is_refused(self, kw, words):
        with pytest.raises(ValidationError, match=words):
            _node(**kw)

    def test_lookups_with_run_may_not_clash_with_params(self):
        with pytest.raises(ValidationError, match="both a lookup and a transform parameter"):
            _node(run="a:b", stream={"params": {"p": 1}, "lookups": {"p": "silver.p"}})


def test_the_compiled_key_round_trips_to_run():
    problems: list = []
    compiled = {
        "type": "streaming",
        "function": {"key": "pipelines.t:clean", "params": {"min": 1}},
        "input": {"dataset": "bronze.raw"},
        "output": {"dataset": "silver.clean"},
    }
    out = decompile_node("clean", compiled, {}, problems)
    assert out["run"] == "pipelines.t:clean"
    assert out["stream"]["params"] == {"min": 1}
    assert "transform" not in out["stream"]


def test_a_registered_transform_stays_a_transform():
    compiled = {"type": "streaming", "function": {"key": "clean", "module": "pipelines.t"}}
    out = decompile_node("clean", compiled, {}, [])
    assert "run" not in out
    assert out["stream"]["transform"] == {"key": "clean", "module": "pipelines.t"}


class TestTheEngineImportsRun:
    def test_a_module_function_is_registered_under_its_key(self):
        registry = TransformationRegistry()
        assert register_entry_point(registry, "json:dumps") is None
        assert registry.get("json:dumps") is __import__("json").dumps

    def test_a_missing_function_says_why(self):
        problem = register_entry_point(TransformationRegistry(), "json:nope")
        assert "could not be imported" in problem and "nope" in problem

    def test_a_plain_name_is_left_to_the_registry(self):
        assert register_entry_point(TransformationRegistry(), "clean") is None
