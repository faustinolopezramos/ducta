"""``ducta check`` reports what ``ducta stream plan`` finds (UX/DX review 2026-12-17).

A stream node whose ``transform.key`` was misspelt passed ``check`` ("The project
is valid") while ``stream plan`` said "transform 'clean_event' is not registered".
"""

from __future__ import annotations

from ducta.core import preflight
from ducta.core.preflight import PreflightReport, _check_stream_plan
from ducta.stream import plan as plan_module
from ducta.stream.plan import ERROR, WARNING, Issue, NodePlan, PipelinePlan


def _plan(*node_issues, pipeline_issues=()):
    node = NodePlan("clean", "src", "sink", "5s", "append", None, issues=list(node_issues))
    return PipelinePlan(pipeline="events", env="dev", nodes=[node], issues=list(pipeline_issues))


def test_a_plan_error_is_a_check_error_named_like_the_others(monkeypatch):
    issue = Issue(ERROR, "transform 'clean_event' is not registered")
    monkeypatch.setattr(plan_module, "plan_pipeline", lambda context, name: _plan(issue))
    report = PreflightReport(pipeline_name="events")

    _check_stream_plan(report, object(), "events")

    assert report.errors == ["Node 'clean': transform 'clean_event' is not registered"]


def test_a_plan_warning_stays_a_warning(monkeypatch):
    issue = Issue(WARNING, "keeps state")
    monkeypatch.setattr(plan_module, "plan_pipeline", lambda context, name: _plan(issue))
    report = PreflightReport(pipeline_name="events")

    _check_stream_plan(report, object(), "events")

    assert report.ok and report.warnings == ["Node 'clean': keeps state"]


def test_what_check_already_said_is_not_said_twice(monkeypatch):
    issue = Issue(ERROR, "a file stream needs a schema")
    monkeypatch.setattr(plan_module, "plan_pipeline", lambda context, name: _plan(issue))
    report = PreflightReport(pipeline_name="events")
    report.error("Node 'clean': a file stream needs a schema")

    _check_stream_plan(report, object(), "events")

    assert len(report.errors) == 1


def test_a_plan_that_cannot_be_built_never_breaks_check(monkeypatch):
    def boom(context, name):
        raise RuntimeError("no context")

    monkeypatch.setattr(plan_module, "plan_pipeline", boom)
    report = PreflightReport(pipeline_name="events")

    _check_stream_plan(report, object(), "events")

    assert report.ok and preflight is not None
