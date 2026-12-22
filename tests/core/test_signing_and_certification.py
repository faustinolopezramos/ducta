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


def _unsigned_certificate(tmp_path):
    from ducta.core.certificate import RunCertificate, write_certificate

    run_dir = tmp_path / "runs" / "r-1"
    cert = RunCertificate(
        run_id="r-1",
        pipeline="etl",
        environment_name="dev",
        status="success",
        started_at="2026-12-15T00:00:00Z",
        ended_at="2026-12-15T00:00:01Z",
        ducta_version="0.0-test",
        duration_seconds=1.0,
        config_fingerprint="cfg",
        nodes=[{"name": "clean", "status": "success"}],
    )
    return write_certificate(cert, run_dir)


def test_a_platform_signing_with_an_ed25519_key_signs_with_ed25519(tmp_path):
    # sign_certificate_file is what a platform signs a run's certificate with: given the
    # private key PEM it made an HMAC over the PEM's bytes, which --public-key refused.
    pytest.importorskip("cryptography")
    from ducta.core.certificate import sign_certificate_file, verify_certificate

    private, public = ducta.generate_ed25519_pair()
    path = sign_certificate_file(_unsigned_certificate(tmp_path), private, "r-1")
    assert json.loads(path.read_text())["signature"].startswith(ducta.ED25519_PREFIX)
    result = verify_certificate(path, public)
    assert result.ok and result.signature == "valid (ed25519)"


def test_a_platform_signing_with_a_secret_still_signs_with_hmac(tmp_path):
    from ducta.core.certificate import sign_certificate_file, verify_certificate

    path = sign_certificate_file(_unsigned_certificate(tmp_path), b"secret", "r-1")
    assert json.loads(path.read_text())["signature"].startswith("hmac-sha256:")
    assert verify_certificate(path, b"secret").signature == "valid"
    assert not verify_certificate(path, b"other").ok


def test_sign_and_verify_digest_say_a_key_of_the_other_kind():
    pytest.importorskip("cryptography")
    private, public = ducta.generate_ed25519_pair()
    signature, _ = ducta.sign_digest(private, "sha256:abc")
    assert ducta.verify_digest(public, "sha256:abc", signature) is True
    assert ducta.verify_digest(public, "sha256:abd", signature) is False
    assert ducta.verify_digest(b"secret", "sha256:abc", signature) is None
    hmac_sig, key_id = ducta.sign_digest(b"secret", "sha256:abc")
    assert ducta.verify_digest(b"secret", "sha256:abc", hmac_sig) is True
    assert ducta.verify_digest(public, "sha256:abc", hmac_sig) is None
    assert len(key_id) == 8
