"""Helpers shared by the tests that came from one module: test_governance_advice.py, test_protected_env_spellings.py, test_run_audit_trail.py, test_sensitive_data_guards.py."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from ducta_server.dependencies import get_current_user
from ducta_server.main import create_app
from ducta_server.models.auth import User


@pytest.fixture
def project(tmp_path, monkeypatch):
    from ducta.console.templates import TemplateGenerator, TemplateType

    monkeypatch.chdir(tmp_path)
    root = tmp_path / "proj"
    TemplateGenerator(root).generate_project(TemplateType.MEDALLION_BASIC, "proj")
    catalog = root / "catalog.yaml"
    catalog.write_text(
        catalog.read_text().replace(
            "  description: Source orders (CSV, JSON or Parquet)\n",
            "  description: Source orders (CSV, JSON or Parquet)\n  metadata: {pii: [category]}\n",
        )
    )
    # An operator's earlier prod run left its bronze output on disk.
    out = root / "data/prod/bronze/etl/raw_data"
    out.mkdir(parents=True)
    pd.DataFrame(
        {"order_id": [999], "category": ["PROD-ONLY-ROW"], "amount": [1.0], "order_date": ["x"]}
    ).to_parquet(out / "part-0.parquet")
    return root


def _as(role: str) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: User(
        id=role, username=role, email=f"{role}@example.com", roles=[role]
    )
    return TestClient(app)


def _user(*perms: str):
    return SimpleNamespace(id="u", has_permission=lambda p: "*" in perms or p in perms)
