"""Sentinel opens incidents for slow, late and stale runs, and archives old ones.

Regressions for the 2026-11-12 review of ducta.ai (Sentinel, child runs).

Each test failed on the code before the fix (see the review's reproduction scripts).
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from ducta.ai.agents.sentinel.engine import Sentinel
from ducta.ai.agents.sentinel.incidents import Incident, Incidents
from ducta.ai.agents.sentinel.triage import RunEvent, event_from_certificate
from tests.ai.agents.sentinel_support import certs  # noqa: F401 — pytest fixtures, used by name

SALES = (
    Path(__file__).parents[3]
    / "src"
    / "ducta"
    / "skills"
    / "ducta"
    / "assets"
    / "examples"
    / "sales"
)


POLICY = "\nsentinel:\n  enabled: true\n  environments: [dev]\n"


class NoRuns:
    def rerun(self, *a: Any) -> None:
        return None


@pytest.fixture
def sales(tmp_path, certs) -> Path:
    root = tmp_path / "sales"
    shutil.copytree(SALES, root)
    (root / "ducta.yaml").write_text((root / "ducta.yaml").read_text() + POLICY)
    return root


def _cert(i: int, duration: float, pipeline: str = "bronze.sales", **kw: Any) -> Dict[str, Any]:
    return {
        "run_id": f"r{i}",
        "pipeline": pipeline,
        "status": "success",
        "started_at": f"2026-11-12T10:{i:02d}:00+00:00",
        "ended_at": f"2026-11-12T10:{i:02d}:30+00:00",
        "duration_seconds": duration,
        "nodes": [],
        **kw,
    }


@pytest.mark.parametrize("via_hook", [False, True])
def test_a_slow_run_opens_an_incident_however_it_was_seen(sales, certs, via_hook):
    certs += [("dev", _cert(i, 10.0)) for i in range(1, 7)]
    sentinel = Sentinel(sales, NoRuns(), notify=False)
    sentinel.run_once(["dev"])  # the first look takes history as seen
    slow = _cert(7, 100.0)
    certs.append(("dev", slow))
    if via_hook:
        sentinel.on_run_finished(event_from_certificate("dev", slow))
    sentinel.run_once(["dev"])
    assert [i.kind for i in Incidents(sales).list()] == ["slow"]


def test_a_slow_run_from_the_server_record_is_found(sales, certs):
    """The hook's event has a duration but no certificate."""
    certs += [("dev", _cert(i, 10.0)) for i in range(1, 7)]
    sentinel = Sentinel(sales, NoRuns(), notify=False)
    sentinel.run_once(["dev"])
    event = RunEvent(
        env="dev", pipeline="bronze.sales", status="success", run_id="srv-1", duration_seconds=90
    )
    sentinel.on_run_finished(event)
    assert [i.kind for i in Incidents(sales).list()] == ["slow"]


def test_a_late_pipeline_opens_an_sla_incident(sales, certs):
    pipeline = sales / "pipelines" / "bronze.sales.yaml"
    pipeline.write_text(
        pipeline.read_text().replace(
            "requires_dates: false\n", "requires_dates: false\nmetadata: {sla: 1h}\n", 1
        )
    )
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    certs.append(("dev", _cert(1, 10.0, started_at=old, ended_at=old)))
    Sentinel(sales, NoRuns(), notify=False).run_once(["dev"])
    assert [i.kind for i in Incidents(sales).list()] == ["sla_miss"]


def test_stale_nodes_open_a_stale_incident(sales, certs, monkeypatch):
    (sales / "ducta.yaml").write_text((sales / "ducta.yaml").read_text() + "  rerun_stale: true\n")
    monkeypatch.setattr(
        "ducta.project_store.staleness.node_freshness",
        lambda store, latest: {
            "land_orders": SimpleNamespace(
                state="stale", pipeline="bronze.sales", node="land_orders"
            )
        },
    )
    monkeypatch.setattr("ducta.runs.certificates.latest_successful", lambda root, env: {})
    Sentinel(sales, NoRuns(), notify=False).run_once(["dev"])
    (incident,) = Incidents(sales).list()
    assert incident.kind == "stale"


def test_old_closed_incidents_are_archived_and_still_readable(tmp_path):
    incidents = Incidents(tmp_path)
    long_ago = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
    old = Incident(id="20260101-000000-aaaaaa", env="dev", pipeline="p", kind="failure")
    old.status, old.resolved_at, old.updated_at = "resolved", long_ago, long_ago
    recent = Incident(id="20261110-000000-bbbbbb", env="dev", pipeline="p", kind="failure")
    recent.status, recent.updated_at = "resolved", datetime.now(timezone.utc).isoformat()
    active = Incident(id="20260102-000000-cccccc", env="dev", pipeline="p", kind="failure")
    active.updated_at = long_ago
    for incident in (old, recent, active):
        incidents.save(incident)

    assert incidents.archive_closed() == [old.id]
    assert {i.id for i in incidents.list()} == {recent.id, active.id}
    assert incidents.get(old.id).status == "resolved"
