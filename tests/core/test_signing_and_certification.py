"""Ed25519 certificates (verified with a public key) and a person's signed certification."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ducta
from ducta.core.certificate import verify_certificate_data

pytest.importorskip("cryptography")
SRC = Path(__file__).resolve().parents[2] / "src"


def _ducta(*args, cwd, env=None):
    full = {**os.environ, "PYTHONPATH": str(SRC), "MLFLOW_DISABLE_AGENT_HINT": "1", **(env or {})}
    full.pop("DUCTA_CERTIFICATE_KEY", None)
    if env is None:
        full.pop("DUCTA_CERTIFICATE_PRIVATE_KEY", None)
    return subprocess.run([sys.executable, "-m", "ducta", *args], cwd=cwd, env=full,
                          capture_output=True, text=True, timeout=300)  # fmt: skip


@pytest.fixture(scope="module")
def signed_run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("signed")
    private, public = ducta.generate_ed25519_pair()
    (tmp / "key.pem").write_bytes(private)
    (tmp / "key.pub.pem").write_bytes(public)
    assert _ducta("init", "project", "--name", "shop", cwd=tmp).returncode == 0
    project = tmp / "shop"
    config = project / "ducta.yaml"
    config.write_text(
        config.read_text().replace("  mode: local", "  engine: pandas\n  mode: local", 1)
    )
    run = _ducta("start", "-p", "etl", "-e", "dev", cwd=project,
                 env={"DUCTA_CERTIFICATE_PRIVATE_KEY": str(tmp / "key.pem")})  # fmt: skip
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    (cert,) = (project / "data" / "dev" / ".ducta" / "runs").glob("*/certificate.json")
    return project, cert, tmp / "key.pem", tmp / "key.pub.pem"


def test_the_certificate_is_signed_with_ed25519_and_verifies_with_the_public_key(signed_run):
    project, cert, _private, public = signed_run
    data = json.loads(cert.read_text())
    assert data["signature"].startswith("ed25519:")
    result = ducta.verify_certificate(cert, signing_key=public.read_bytes())
    assert result.ok and result.level == "authenticated", result.reason
    run_id = data["run_id"][:8]
    cli = _ducta(
        "certify",
        "verify",
        "--run-id",
        run_id,
        "--env",
        "dev",
        "--public-key",
        str(public),
        cwd=project,
    )
    assert cli.returncode == 0, cli.stdout + cli.stderr


def test_a_tampered_certificate_fails_and_a_wrong_key_kind_is_said(signed_run, tmp_path):
    _project, cert, _private, public = signed_run
    data = json.loads(cert.read_text())
    _other_private, other_public = ducta.generate_ed25519_pair()
    assert not verify_certificate_data(data, signing_key=other_public).ok
    assert "different kinds" in verify_certificate_data(data, signing_key=b"hmac-secret").reason
    forged = {**data, "status": "success", "signature": data["signature"][:-4] + "AAAA"}
    assert not verify_certificate_data(forged, signing_key=public.read_bytes()).ok
