"""The setup wizard shows Java and PySpark (UX/DX review 2026-11-18).

They are what breaks a local run most often; ``/health/platform`` now reports
them with the known problems of the pair, to callers on this machine only.
"""

from __future__ import annotations

import pytest

from ducta.runtime_check import Stack
from ducta_server.utils import platform_utils

fastapi = pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def java21_spark35(monkeypatch):
    platform_utils.get_spark_stack.cache_clear()
    monkeypatch.setattr(
        "ducta.runtime_check.detect",
        lambda: Stack(python=(3, 13), pyspark="3.5.9", pandas="2.2.3", java=21),
    )
    yield
    platform_utils.get_spark_stack.cache_clear()


def test_the_stack_names_java_pyspark_and_the_arrow_problem(java21_spark35):
    stack = platform_utils.get_spark_stack()
    assert stack["java"] == "21" and stack["pyspark"] == "3.5.9"
    assert any("Arrow" in p for p in stack["stack_problems"])


def test_a_remote_caller_does_not_get_them(java21_spark35):
    from ducta_server.routes.health import router

    app = FastAPI()
    app.include_router(router)
    body = TestClient(app).get("/health/platform").json()  # host "testclient": not loopback
    assert "pyspark" in platform_utils.get_platform_info()
    assert (
        body.get("java") is None
        and body.get("pyspark") is None
        and body.get("stack_problems") == []
    )
