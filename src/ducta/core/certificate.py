"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from loguru import logger  # type: ignore

from ducta.core.context_utils import get_context_value as _ctx_get
from ducta.fsio import atomic_write_text
from ducta.redaction import redact_text

# 1.6: an ML node that scored with a registered model records it under ``ml.model``
# (source, name, the version the run pinned, artifact hash).
# 1.7: ``mlops_run_id``, the tracked run of an ML pipeline (absent when there is none).
# 1.8: a stream node's entry carries ``stream`` (state, totals, batches, rows read,
# written and quarantined, gate verdicts), and an asynchronous streaming run is
# certified when it ends.
# 1.9: ``run_window`` (the --start-date/--end-date the run used) and
# ``reproduction_of`` (the run a ``--reproduce`` re-ran), each only when set.
# 1.10: ``triggered_by`` (the run whose failed checks started this one through its
# pipeline's ``retrain:``), and an ML node's ``ml.registered`` (the versions it
# registered), each only when set.
# 1.11: ``started_by`` — who started the run: ``{"via": "server", "user_id": ...}`` (the
# API server's user; no id when auth is off) or ``{"via": "cli", "user": <OS user>}``.
# 1.12: ``compiled_from``, written by Ducta 0.4 development builds; no longer written.
SCHEMA_VERSION = "1.12"
_HASH_PREFIX = "sha256:"
_SIG_PREFIX = "hmac-sha256:"
_SIGNING_KEY_ENV = "DUCTA_CERTIFICATE_KEY"
#: Set to ``server`` by the API server in the environment of a run's own process: the run
#: writes its certificate unsigned and the server signs it once the process has ended
#: (:func:`sign_certificate_file`). The key never reaches the pipeline's code.
SIGNER_ENV = "DUCTA_CERTIFICATE_SIGNER"
#: The context attribute listing the certificates this process wrote for the server to sign.
TO_SIGN_ATTR = "_certificates_to_sign"


def signed_by_server() -> bool:
    """Whether this run's certificates are signed by the server that started the process."""
    return os.environ.get(SIGNER_ENV, "").strip().lower() == "server"


def resolve_signing_key(context: Any) -> Optional[bytes]:
    """The key certificates are signed with: an Ed25519 private key PEM when
    ``DUCTA_CERTIFICATE_PRIVATE_KEY`` names one (:mod:`ducta.core.signing`), else the
    HMAC key from ``DUCTA_CERTIFICATE_KEY`` or config; None if neither is set."""
    from ducta.core.settings import CoreSettings
    from ducta.core.signing import private_key_from_env

    private = private_key_from_env()
    if private is not None:
        return private
    key = os.environ.get(_SIGNING_KEY_ENV)
    if not key:
        key = CoreSettings.from_context(context).certificate_signing_key
        if key:
            logger.warning(
                "Run Certificate signing key read from 'global_config.certificate_signing_key'. "
                "Prefer the {} environment variable: a key in a config file is usually "
                "committed to version control, and a short/low-entropy value can be recovered "
                "from the public 'key_id' field of any certificate it signs.",
                _SIGNING_KEY_ENV,
            )
    if not key:
        return None
    return str(key).encode("utf-8")


def resolve_signing_key_from_dir(project_root: Path) -> Optional[bytes]:
    """Resolve the signing key for a project directory that has no live ``Context``.

    Reads ``settings`` of the project's ``ducta.yaml`` (the project at
    ``project_root`` or in its ``config/`` folder); the environment variable
    still wins, as in :func:`resolve_signing_key`.
    """
    gs: Dict[str, Any] = {}
    try:
        from ducta.setting.project.loader import (
            compile_project,
            find_project_root,
            validate_project,
        )

        root = find_project_root(Path(project_root))
        if root is not None:
            gs = compile_project(validate_project(root, None))["global_config"]
    except Exception as e:  # noqa: BLE001
        logger.debug("Could not read the project in {} for a signing key: {}", project_root, e)
    return resolve_signing_key(gs)


def key_id_of(key: bytes) -> str:
    """A short, non-secret identifier for a signing key (first 8 hex of its SHA-256)."""
    return hashlib.sha256(key).hexdigest()[:8]


def _canonical_json(payload: Any) -> str:
    """Deterministic JSON for hashing: sorted keys, compact, str-coerced fallbacks."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _sha256(text: str) -> str:
    return _HASH_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def config_fingerprint(context: Any) -> str:
    """Hash the five config documents so a config change is visible in the certificate."""
    configs = {
        name: _ctx_get(context, name, {}) or {}
        for name in (
            "global_config",
            "pipelines_config",
            "nodes_config",
            "input_config",
            "output_config",
        )
    }
    return _sha256(_canonical_json(configs))


_config_fingerprint = config_fingerprint


def _quality_extension_fingerprints(context: Any) -> Dict[str, Any]:
    """Hash the custom-check modules named in ``quality.extensions``."""
    try:
        from ducta.core.code_fingerprint import fingerprint_module

        gs = _ctx_get(context, "global_config", {}) or {}
        quality = gs.get("quality") if isinstance(gs, dict) else None
        paths = (quality or {}).get("extensions") if isinstance(quality, dict) else None
        if not paths:
            return {}
        return {str(path): fingerprint_module(str(path)) for path in paths}
    except Exception as e:  # noqa: BLE001 — a certificate must never break a run
        logger.debug("Quality extension fingerprinting skipped: {}", e)
        return {}


def _quality_summary(context: Any) -> List[Dict[str, Any]]:
    """Per-node quality outcomes for the certificate."""
    from ducta.core.ledger import ledger_for

    results = ledger_for(context).quality_results
    if results:
        return list(results)

    entries: List[Dict[str, Any]] = []
    for path in _ctx_get(context, "quality_output_paths", []) or []:
        entries.append(
            {
                "report_type": getattr(path, "report_type", None),
                "node": getattr(path, "node_name", None),
                "run_id": getattr(path, "run_id", None),
                "output_path": getattr(path, "output_path", None),
                "format": getattr(path, "format", None),
                "rows_written": getattr(path, "rows_written", None),
            }
        )
    return entries


@dataclass
class RunCertificate:
    """A verifiable record of one pipeline run."""

    run_id: str
    pipeline: str
    environment_name: str
    status: str
    started_at: str
    ended_at: str
    ducta_version: str
    schema_version: str = SCHEMA_VERSION
    duration_seconds: Optional[float] = None
    config_fingerprint: str = ""
    environment: Dict[str, Any] = field(default_factory=dict)
    nodes: List[Dict[str, Any]] = field(default_factory=list)
    inputs: Dict[str, Any] = field(default_factory=dict)
    outputs: Dict[str, Any] = field(default_factory=dict)
    quality: List[Dict[str, Any]] = field(default_factory=list)
    code: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    mlops_run_id: Optional[str] = None
    run_window: Optional[Dict[str, Optional[str]]] = None
    reproduction_of: Optional[str] = None
    triggered_by: Optional[Dict[str, Any]] = None
    started_by: Optional[Dict[str, Any]] = None
    evidence_complete: bool = True
    evidence_gaps: List[str] = field(default_factory=list)
    signed: bool = False
    evidence_level: str = "record"
    certificate_hash: str = ""
    signature: Optional[str] = None
    key_id: Optional[str] = None

    def content(self) -> Dict[str, Any]:
        """The certificate as a dict, excluding the self-hash (what the hash is over)."""
        data = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "pipeline": self.pipeline,
            "environment_name": self.environment_name,
            "status": self.status,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_seconds": self.duration_seconds,
            "ducta_version": self.ducta_version,
            "config_fingerprint": self.config_fingerprint,
            "environment": self.environment,
            "nodes": self.nodes,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "quality": self.quality,
            "code": self.code,
            "error": self.error,
            "evidence_complete": self.evidence_complete,
            "evidence_gaps": self.evidence_gaps,
            "signed": self.signed,
            "evidence_level": self.evidence_level,
        }
        # Only when there is a tracked run: a certificate without one keeps the exact
        # content (and hash) it always had.
        if self.mlops_run_id:
            data["mlops_run_id"] = self.mlops_run_id
        if self.run_window:
            data["run_window"] = self.run_window
        if self.reproduction_of:
            data["reproduction_of"] = self.reproduction_of
        if self.triggered_by:
            data["triggered_by"] = self.triggered_by
        if self.started_by:
            data["started_by"] = self.started_by
        return data

    def compute_hash(self) -> str:
        """SHA-256 over the canonical content (independent of the stored hash)."""
        return _sha256(_canonical_json(self.content()))

    def sign(self, key: bytes) -> None:
        """Attach a signature over the certificate hash: Ed25519 when *key* is a private
        key PEM, HMAC-SHA256 otherwise (attribution)."""
        from ducta.core.signing import ed25519_sign, is_pem

        self.signed = True
        if is_pem(key):
            self.signature, self.key_id = ed25519_sign(key, self.compute_hash())
            return
        digest = hmac.new(key, self.compute_hash().encode("utf-8"), hashlib.sha256).hexdigest()
        self.signature = _SIG_PREFIX + digest
        self.key_id = key_id_of(key)

    def sealed(self) -> Dict[str, Any]:
        """Full certificate dict with hash (and signature, when present)."""
        data = self.content()
        data["certificate_hash"] = self.compute_hash()
        if self.signature:
            data["signature"] = self.signature
            data["key_id"] = self.key_id
        return data


def _build_code_block(context: Any, ledger: Any) -> Dict[str, Any]:
    """Assemble the certificate's ``code`` block from the ledger and config."""
    try:
        block: Dict[str, Any] = {"nodes": ledger.code_fingerprints}
    except Exception as e:  # noqa: BLE001
        logger.debug("Code fingerprints unreadable from ledger: {}", e)
        block = {"nodes": {}}

    extensions = _quality_extension_fingerprints(context)
    if extensions:
        block["quality_extensions"] = extensions
    return block


def _evidence_level(context: Any) -> str:
    from ducta.core.settings import CoreSettings

    try:
        return CoreSettings.from_context(context).evidence_level
    except Exception as e:  # noqa: BLE001
        logger.debug("Could not resolve evidence_level for certificate: {}", e)
        return "record"


def _reproduction_of(context: Any) -> Optional[str]:
    """The run id a ``--reproduce`` run re-runs (set by ``core.scratch``), else None."""
    value = getattr(context, "reproduction_of", None)
    return value if isinstance(value, str) and value else None


def _triggered_by(context: Any) -> Optional[Dict[str, Any]]:
    """The run whose ``retrain:`` started this one (set by the executor), else None."""
    value = getattr(context, "triggered_by", None)
    return dict(value) if isinstance(value, dict) and value else None


def _started_by(context: Any) -> Optional[Dict[str, Any]]:
    """Who started the run: what the API server set on the context, else the OS user of a
    CLI run. Sealed with the rest, so the certificate says who as well as what."""
    value = getattr(context, "started_by", None)
    if isinstance(value, dict) and value:
        return {str(k): str(v) for k, v in value.items() if v is not None}
    try:
        import getpass

        return {"via": "cli", "user": getpass.getuser()}
    except Exception:  # noqa: BLE001 — no login name (a container without one)
        return {"via": "cli"}


def build_certificate(
    context: Any,
    *,
    run_id: str,
    pipeline: str,
    environment_name: str,
    status: str,
    started_at: datetime,
    ended_at: datetime,
    ducta_version: str,
    error: Optional[str] = None,
    mlops_run_id: Optional[str] = None,
    run_window: Optional[Tuple[Optional[str], Optional[str]]] = None,
) -> RunCertificate:
    """Assemble a certificate from the evidence the run left on ``context``."""
    try:
        from ducta.mlrun.environment import EnvironmentSnapshot

        environment = EnvironmentSnapshot.capture().to_dict()
    except Exception as e:  # noqa: BLE001
        logger.debug("Environment capture for certificate failed: {}", e)
        environment = {}

    from ducta.core.ledger import ledger_for

    ledger = ledger_for(context)

    cert = RunCertificate(
        run_id=run_id,
        pipeline=pipeline,
        environment_name=environment_name,
        status=status,
        started_at=started_at.astimezone(timezone.utc).isoformat(),
        ended_at=ended_at.astimezone(timezone.utc).isoformat(),
        duration_seconds=round((ended_at - started_at).total_seconds(), 3),
        ducta_version=ducta_version,
        config_fingerprint=_config_fingerprint(context),
        environment=environment,
        nodes=sorted(ledger.node_details, key=lambda n: str(n.get("name", ""))),
        inputs=ledger.input_fingerprints,
        outputs=ledger.output_fingerprints,
        quality=_quality_summary(context),
        code=_build_code_block(context, ledger),
        error=redact_text(error),
        mlops_run_id=mlops_run_id or None,
        run_window=(
            {"start_date": run_window[0], "end_date": run_window[1]}
            if run_window and any(run_window)
            else None
        ),
        reproduction_of=_reproduction_of(context),
        triggered_by=_triggered_by(context),
        started_by=_started_by(context),
        evidence_complete=ledger.evidence_complete,
        evidence_gaps=ledger.record_failures,
        evidence_level=_evidence_level(context),
    )
    cert.certificate_hash = cert.compute_hash()
    return cert


def certificate_dir(context: Any, run_id: str) -> Path:
    """Resolve the run certificate directory for this run."""
    from ducta.core.settings import CoreSettings

    # A reproduction writes its datasets elsewhere but its certificate with the
    # real ones (``core.scratch.prepare_reproduction`` pins the directory).
    pinned = getattr(context, "pinned_certificate_dir", None)
    if isinstance(pinned, str) and pinned:
        return Path(pinned) / run_id
    settings = CoreSettings.from_context(context)
    return Path(settings.run_certificate_dir) / run_id


def iter_certificate_dirs(base_dir: Path) -> Iterator[Tuple[str, Path]]:
    """Yield ``(run_id, run_dir)`` for every certificate under ``base_dir``."""
    if not base_dir.is_dir():
        return
    for entry in sorted(base_dir.iterdir()):
        if entry.is_dir() and (entry / "certificate.json").is_file():
            yield entry.name, entry


def find_certificate_dir(base_dir: Path, run_id: str) -> Optional[Path]:
    """Resolve a single run's certificate directory under ``base_dir``."""
    candidate = base_dir / run_id
    return candidate if (candidate / "certificate.json").is_file() else None


def search_environments(project_dir: Optional[Path]) -> List[str]:
    """The canonical environments plus the ones the project declares.

    Searching only the canonical ones missed every certificate of a declared
    environment such as ``qa`` or ``sandbox_alice``.
    """
    from ducta.setting.environments import DEFAULT_ENVIRONMENTS

    envs = list(DEFAULT_ENVIRONMENTS)
    if project_dir is not None:
        try:
            from ducta.setting.project.loader import validate_project

            declared = list(validate_project(project_dir).project.environments)
        except Exception:  # noqa: BLE001 — a broken project still has the canonical ones
            declared = []
        envs += [e for e in declared if e not in envs]
    return envs


def candidate_runs_dirs(
    project_dir: Path,
    envs: Iterable[str],
    runs_dir_for: Callable[[str], Optional[Path]],
) -> List[Tuple[Optional[str], Path]]:
    """``[(env, runs_dir), ...]`` to search for a project's run certificates.

    ``runs_dir_for(env)`` is the environment's configured ``run_certificate_dir``
    (None when it can't be resolved). A relative one is looked for under the
    project root, where ``ducta start`` runs, and under ``<project>/<env>``,
    where the API server runs a project whose relative paths only exist there
    (``ducta.runs.context.select_execution_cwd``). The CLI and the web
    UI used to search one each, so neither saw the other's runs.
    """
    dirs: List[Tuple[Optional[str], Path]] = []
    seen: set = set()
    for env in envs:
        runs_dir = runs_dir_for(env)
        if runs_dir is None:
            continue
        if runs_dir.is_absolute():
            bases = [runs_dir]
        else:
            bases = [project_dir / runs_dir, project_dir / env / runs_dir]
        for candidate in bases:
            if candidate.is_dir() and candidate not in seen:
                seen.add(candidate)
                dirs.append((env, candidate))
    return dirs


def is_enabled(context: Any) -> bool:
    """Run certificates are on by default; disable with ``evidence_level: off``."""
    from ducta.core.settings import CoreSettings

    return CoreSettings.from_context(context).enable_run_certificate


def _storage_configured() -> bool:
    """Whether a StorageBackend was chosen (``DUCTA_STORAGE_BACKEND`` or ``DUCTA_STORAGE_PATH``).

    The copy there is for a shared store (S3, a team folder) the API reads back. Without
    one it went to ``~/.ducta/storage`` on every run, never pruned: thousands of
    certificates of every project on the machine, kept nowhere a user looks.
    """
    return bool(os.environ.get("DUCTA_STORAGE_BACKEND") or os.environ.get("DUCTA_STORAGE_PATH"))


def write_certificate(cert: RunCertificate, run_dir: Path) -> Path:
    """Atomically write ``certificate.json`` into ``run_dir``; return its path.

    Also copied to the StorageBackend when one is configured (:func:`_storage_configured`).
    """
    return _write_sealed(cert.sealed(), run_dir, cert.run_id)


def sign_certificate_file(path: Path, key: bytes, run_id: str) -> Path:
    """Sign the unsigned certificate at *path*, written by run *run_id*'s own process.

    For the API server, which keeps the signing key out of that process. Refused
    (``ValueError``) when the file is not that run's certificate, is already signed, or
    was altered after it was written (its hash no longer matches): the server signs only
    the certificate of a run it started, as that run wrote it.
    """
    path = Path(path)
    if path.name != "certificate.json" or path.parent.name != run_id:
        raise ValueError(f"{path} is not the certificate of run {run_id}")
    data = load_certificate(path)
    if data.get("run_id") != run_id:
        raise ValueError(f"{path} names run {data.get('run_id')!r}, not {run_id}")
    if data.get("signature"):
        raise ValueError(f"{path} is already signed")
    content = {
        k: v for k, v in data.items() if k not in ("certificate_hash", "signature", "key_id")
    }
    if _sha256(_canonical_json(content)) != data.get("certificate_hash"):
        raise ValueError(f"{path} was altered after the run wrote it (hash mismatch)")
    content["signed"] = True
    digest = _sha256(_canonical_json(content))
    sealed = {
        **content,
        "certificate_hash": digest,
        "signature": _SIG_PREFIX
        + hmac.new(key, digest.encode("utf-8"), hashlib.sha256).hexdigest(),
        "key_id": key_id_of(key),
    }
    return _write_sealed(sealed, path.parent, run_id)


def _write_sealed(sealed: Dict[str, Any], run_dir: Path, run_id: str) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    target = run_dir / "certificate.json"
    payload = json.dumps(sealed, indent=2, default=str)
    atomic_write_text(target, payload)

    if not _storage_configured():
        return target
    try:
        from ducta.core.storage import get_storage_backend

        storage = get_storage_backend()
        storage.put_object(f"certificates/{run_id}/certificate.json", payload.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.debug("StorageBackend certificate sync failed for {id}: {exc}", id=run_id, exc=exc)

    return target


def load_certificate(path: Path) -> Dict[str, Any]:
    """Load a certificate JSON file as a dict."""
    data: Dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    return data


LEVEL_INTEGRITY = "integrity"
LEVEL_AUTHENTICATED = "authenticated"


@dataclass
class VerifyResult:
    """Outcome of verifying a certificate's integrity."""

    ok: bool
    run_id: Optional[str]
    reason: str
    signature: str = "unsigned"
    level: str = "none"
    policy_satisfied: bool = True


def verify_certificate(path: Path, signing_key: Optional[bytes] = None) -> VerifyResult:
    """Confirm the certificate at *path* was not altered; when signed and keyed, check the signature."""
    try:
        data = load_certificate(path)
    except Exception as e:  # noqa: BLE001
        return VerifyResult(ok=False, run_id=None, reason=f"could not read certificate: {e}")
    return verify_certificate_data(data, signing_key=signing_key)


def verify_certificate_data(
    data: Dict[str, Any], signing_key: Optional[bytes] = None
) -> VerifyResult:
    """Confirm an already-parsed certificate dict was not altered; check the signature when keyed."""
    run_id = data.get("run_id")
    stored = data.get("certificate_hash")
    if not stored:
        return VerifyResult(ok=False, run_id=run_id, reason="certificate has no certificate_hash")

    content = {
        k: v for k, v in data.items() if k not in ("certificate_hash", "signature", "key_id")
    }
    recomputed = _sha256(_canonical_json(content))
    if recomputed != stored:
        return VerifyResult(
            ok=False,
            run_id=run_id,
            reason=f"hash mismatch — certificate was modified (stored {stored}, recomputed {recomputed})",
        )

    stored_sig = data.get("signature")
    if not stored_sig:
        if data.get("signed"):
            return VerifyResult(
                ok=False,
                run_id=run_id,
                reason=(
                    "certificate declares signed=true but carries no signature — "
                    "the signature was removed"
                ),
                signature="stripped",
            )
        if "signed" not in data and signing_key is not None:
            return VerifyResult(
                ok=False,
                run_id=run_id,
                reason=(
                    "certificate predates the signed marker (schema < 1.3) and carries no "
                    "signature, so a removed signature cannot be ruled out; a signing key "
                    "was provided, so authorship cannot be attested. Verify without a key "
                    "to check integrity only, or re-issue the certificate."
                ),
                signature="unverifiable",
            )
        if data.get("evidence_level") == "signed":
            return VerifyResult(
                ok=False,
                run_id=run_id,
                reason=(
                    "certificate was issued under evidence_level=signed but carries " "no signature"
                ),
            )
        if signing_key is not None:
            # A genuinely unsigned certificate stays valid (a project may adopt a key
            # later), but a key was given and there is nothing to check it against: say so
            # instead of the generic line, since a signed certificate rewritten as unsigned
            # (hash recomputed) looks exactly like this. `evidence_level: signed` is what
            # makes a missing signature a failure.
            return VerifyResult(
                ok=True,
                run_id=run_id,
                reason=(
                    "integrity OK — but this certificate is unsigned and a signing key was "
                    "provided: authorship is NOT attested (nothing to check the key against). "
                    "If this run should have been signed, treat it as tampered with"
                ),
                level=LEVEL_INTEGRITY,
            )
        return VerifyResult(
            ok=True,
            run_id=run_id,
            reason=(
                "integrity OK — unsigned: detects corruption, not deliberate tampering "
                "(anyone who edits a field can recompute the hash)"
            ),
            level=LEVEL_INTEGRITY,
        )
    if signing_key is None:
        policy_signed = data.get("evidence_level") == "signed"
        reason = (
            "integrity OK — signed, but the signature was NOT checked (no key "
            "provided); provide the key to rule out deliberate tampering"
        )
        if policy_signed:
            reason += (
                ". This certificate's policy (evidence_level=signed) requires "
                "authentication — verification is incomplete without the key"
            )
        return VerifyResult(
            ok=True,
            run_id=run_id,
            reason=reason,
            signature="present (no key)",
            level=LEVEL_INTEGRITY,
            policy_satisfied=not policy_signed,
        )
    from ducta.core.signing import ED25519_PREFIX, ed25519_verify, is_pem

    if str(stored_sig).startswith(ED25519_PREFIX) or is_pem(signing_key):
        if not (str(stored_sig).startswith(ED25519_PREFIX) and is_pem(signing_key)):
            return VerifyResult(
                ok=False,
                run_id=run_id,
                reason=(
                    "the signature and the key are of different kinds (Ed25519 needs the "
                    "public key PEM: --public-key; HMAC needs DUCTA_CERTIFICATE_KEY)"
                ),
                signature="invalid",
            )
        if ed25519_verify(signing_key, stored, str(stored_sig)):
            return VerifyResult(
                ok=True,
                run_id=run_id,
                reason="hash matches and Ed25519 signature valid — untampered, verified with a public key",
                signature="valid (ed25519)",
                level=LEVEL_AUTHENTICATED,
            )
        return VerifyResult(
            ok=False,
            run_id=run_id,
            reason="Ed25519 signature does not match — certificate or signature was altered",
            signature="invalid",
        )
    expected = (
        _SIG_PREFIX + hmac.new(signing_key, stored.encode("utf-8"), hashlib.sha256).hexdigest()
    )
    if hmac.compare_digest(expected, stored_sig):
        return VerifyResult(
            ok=True,
            run_id=run_id,
            reason="hash matches and signature valid — untampered",
            signature="valid",
            level=LEVEL_AUTHENTICATED,
        )
    return VerifyResult(
        ok=False,
        run_id=run_id,
        reason="signature mismatch — not signed by the provided key",
        signature="invalid",
    )


def logical_fingerprint(fp: Dict[str, Any]) -> tuple:
    """The reproducibility-relevant identity of a dataset."""
    return (
        fp.get("algorithm"),
        fp.get("schema_hash"),
        fp.get("row_count"),
        fp.get("content_hash") or fp.get("sample_hash"),
    )


def fingerprints_comparable(a: Dict[str, Any], b: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """Whether two serialized fingerprints may be compared at all, and why not."""
    from ducta.mlrun.fingerprint import comparable

    return comparable(a, b)


def diff_certificates(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    """Structural diff between two certificates: identity, config, outputs, quality."""
    outputs_a = a.get("outputs", {}) or {}
    outputs_b = b.get("outputs", {}) or {}
    output_rows = []
    for key in sorted(set(outputs_a) | set(outputs_b)):
        fp_a = outputs_a.get(key)
        fp_b = outputs_b.get(key)
        reason: Optional[str] = None
        match: Optional[bool]
        if fp_a is None or fp_b is None:
            match = False
        else:
            ok, reason = fingerprints_comparable(fp_a, fp_b)
            match = (logical_fingerprint(fp_a) == logical_fingerprint(fp_b)) if ok else None
        output_rows.append(
            {
                "key": key,
                "in_a": fp_a is not None,
                "in_b": fp_b is not None,
                "match": match,
                "not_comparable_reason": reason,
            }
        )

    def _quality_key(entry: Dict[str, Any]) -> tuple:
        return (entry.get("node"), entry.get("phase"))

    quality_a = {_quality_key(q): q for q in (a.get("quality", []) or [])}
    quality_b = {_quality_key(q): q for q in (b.get("quality", []) or [])}
    quality_rows = []
    for key in sorted(set(quality_a) | set(quality_b), key=lambda k: (k[0] or "", k[1] or "")):
        qa = quality_a.get(key)
        qb = quality_b.get(key)
        quality_rows.append(
            {
                "node": key[0],
                "phase": key[1],
                "passed_a": qa.get("passed") if qa else None,
                "passed_b": qb.get("passed") if qb else None,
                "errors_a": qa.get("errors") if qa else None,
                "errors_b": qb.get("errors") if qb else None,
                "match": (
                    qa is not None and qb is not None and qa.get("passed") == qb.get("passed")
                ),
            }
        )

    model_rows = _model_rows(a, b)
    models_match = all(row["match"] for row in model_rows)

    config_fingerprint_match = bool(a.get("config_fingerprint")) and a.get(
        "config_fingerprint"
    ) == b.get("config_fingerprint")
    pipeline_match = a.get("pipeline") == b.get("pipeline")
    environment_match = a.get("environment_name") == b.get("environment_name")
    status_match = a.get("status") == b.get("status")
    outputs_match = all(row["match"] is not False for row in output_rows) if output_rows else True
    outputs_comparable = all(row["match"] is not None for row in output_rows)

    return {
        "outputs_comparable": outputs_comparable,
        "run_a": a.get("run_id"),
        "run_b": b.get("run_id"),
        "pipeline_a": a.get("pipeline"),
        "pipeline_b": b.get("pipeline"),
        "pipeline_match": pipeline_match,
        "environment_match": environment_match,
        "status_a": a.get("status"),
        "status_b": b.get("status"),
        "status_match": status_match,
        "config_fingerprint_match": config_fingerprint_match,
        "outputs": output_rows,
        "outputs_match": outputs_match,
        "quality": quality_rows,
        "models": model_rows,
        "models_match": models_match,
        "identical": pipeline_match
        and environment_match
        and status_match
        and config_fingerprint_match
        and outputs_match
        and models_match,
    }


def _served_models(cert: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """node name → the model it scored with (schema >= 1.6)."""
    return {
        str(n.get("name")): n["ml"]["model"]
        for n in cert.get("nodes", []) or []
        if isinstance(n, dict) and isinstance(n.get("ml"), dict) and n["ml"].get("model")
    }


def _model_identity(model: Optional[Dict[str, Any]]) -> Optional[tuple]:
    if not model:
        return None
    return (
        model.get("source"),
        model.get("name"),
        model.get("version"),
        model.get("artifact_sha256"),
    )


def _model_rows(a: Dict[str, Any], b: Dict[str, Any]) -> List[Dict[str, Any]]:
    models_a, models_b = _served_models(a), _served_models(b)
    rows = []
    for node in sorted(set(models_a) | set(models_b)):
        ma, mb = models_a.get(node), models_b.get(node)
        rows.append(
            {
                "node": node,
                "model_a": f"{ma.get('name')} v{ma.get('version')}" if ma else None,
                "model_b": f"{mb.get('name')} v{mb.get('version')}" if mb else None,
                "match": _model_identity(ma) == _model_identity(mb),
            }
        )
    return rows
