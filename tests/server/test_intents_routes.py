"""The intents API: list with state, read one, prove its code again (no model)."""

from __future__ import annotations

from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi", reason="intent route tests require the api extra")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ducta_server.dependencies import get_current_user, get_source_path  # noqa: E402
from ducta_server.models.auth import User  # noqa: E402
from ducta_server.routes import intents as intents_route  # noqa: E402
from tests.intent.conftest import GOOD_CODE, make_project, write_code  # noqa: E402


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    project = tmp_path / "projects" / "shop"
    project.mkdir(parents=True)
    make_project(project)
    return tmp_path


@pytest.fixture()
def project(workspace: Path) -> Path:
    return workspace / "projects" / "shop"


def _client(workspace: Path, roles) -> TestClient:
    app = FastAPI()
    app.include_router(intents_route.router, prefix="/api")
    app.dependency_overrides[get_source_path] = lambda: workspace
    app.dependency_overrides[get_current_user] = lambda: User(
        id="u", username="u", email="u@ducta.local", roles=roles
    )
    return TestClient(app)


def test_the_list_shows_each_intent_and_its_state(workspace: Path):
    resp = _client(workspace, ["viewer"]).get("/api/projects/shop/intents")
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "name": "daily_store_sales",
            "state": "not_compiled",
            "details": ["no lock: never compiled"],
            "next_step": "ducta compile daily_store_sales",
            "edited_by": None,
            "verified": {},
            "type": "batch",
        }
    ]


def test_one_intent_reads_with_its_columns_and_examples(workspace: Path):
    body = _client(workspace, ["viewer"]).get("/api/projects/shop/intents/daily_store_sales").json()
    assert body["produces"] == "gold.daily_store_sales"
    assert [c["name"] for c in body["columns"] if c["in_grain"]] == ["store_id", "sale_date"]
    assert body["examples"][0] == {
        "name": "a return subtracts from its sale day",
        "rows_in": 2,
        "rows_out": 1,
    }
    assert body["lock"] is None and body["text"].startswith("intent: 1")


def test_an_unknown_or_odd_name_is_a_404(workspace: Path):
    client = _client(workspace, ["viewer"])
    assert client.get("/api/projects/shop/intents/nope").status_code == 404
    assert client.get("/api/projects/shop/intents/..%2Fx").status_code == 404


def test_a_viewer_cannot_prove_and_relock(workspace: Path):
    resp = _client(workspace, ["viewer"]).post(
        "/api/projects/shop/intents/daily_store_sales/verify"
    )
    assert resp.status_code == 403


@pytest.mark.spark
def test_verify_proves_the_code_in_a_child_and_writes_the_lock(workspace: Path, project: Path):
    write_code(project, GOOD_CODE)
    resp = _client(workspace, ["admin"]).post("/api/projects/shop/intents/daily_store_sales/verify")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["locked"] is True and body["result"]["ok"] is True
    listed = _client(workspace, ["viewer"]).get("/api/projects/shop/intents").json()
    assert listed[0]["state"] == "in_sync" and listed[0]["edited_by"] == "human"


def test_verify_answers_429_when_the_proofs_are_all_running(workspace: Path, monkeypatch):
    held = [
        intents_route._VERIFYING.acquire(blocking=False)
        for _ in range(intents_route._MAX_VERIFYING)
    ]
    try:
        assert all(held)
        resp = _client(workspace, ["admin"]).post(
            "/api/projects/shop/intents/daily_store_sales/verify"
        )
        assert resp.status_code == 429
    finally:
        for _ in held:
            intents_route._VERIFYING.release()


def test_a_streaming_intent_reads_with_its_stream_and_lookups(workspace: Path, project: Path):
    from tests.intent.intent_kinds_support import STREAM_INTENT

    (project / "intents" / "events_clean.intent.yaml").write_text(STREAM_INTENT)
    client = _client(workspace, ["viewer"])
    listed = {i["name"]: i["type"] for i in client.get("/api/projects/shop/intents").json()}
    assert listed == {"daily_store_sales": "batch", "events_clean": "streaming"}
    detail = client.get("/api/projects/shop/intents/events_clean").json()
    assert detail["type"] == "streaming"
    assert detail["stream_source"] == "raw.shop.events"
    assert detail["lookups"] == {"customers": "silver.crm.customers"}
    assert detail["output_mode"] == "append" and detail["ml_stage"] is None
    assert detail["input_intents"] == {}
    # A batch intent producing the looked-up table: the stream's detail names it.
    (project / "intents" / "customers_dim.intent.yaml").write_text(
        "intent: 1\nwant: x\nfrom: [raw_sales]\nproduces: silver.crm.customers\n"
    )
    detail = client.get("/api/projects/shop/intents/events_clean").json()
    assert detail["input_intents"] == {"silver.crm.customers": "customers_dim"}
