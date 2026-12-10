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

import threading
from typing import Any, Dict, List, Optional, cast

from loguru import logger  # type: ignore

from ducta.core.context_utils import get_context_value, set_context_value
from ducta.redaction import redact_text

RUN_ID_ATTR = "_run_id"
RETRAIN_ATTR = "_retrain"
NODE_DETAILS_ATTR = "_run_node_details"
QUALITY_RESULTS_ATTR = "_quality_results"
CODE_FINGERPRINTS_ATTR = "_code_fingerprints"
INPUT_FINGERPRINTS_ATTR = "_input_fingerprints"
OUTPUT_FINGERPRINTS_ATTR = "_output_fingerprints"
PREVIOUS_INPUT_FINGERPRINTS_ATTR = "_previous_input_fingerprints"


class RunLedger:
    """Thread-safe record of what one pipeline run produced."""

    def __init__(self, context: Any, run_id: Optional[str] = None) -> None:
        self._context = context
        self._lock = threading.RLock()
        self._record_failures: List[str] = []
        if run_id is not None:
            self.run_id = run_id

    @classmethod
    def start(cls, context: Any, run_id: str) -> "RunLedger":
        """Begin a run: stamp the id and clear the previous run's evidence."""
        ledger = ledger_for(context)
        ledger.reset()
        ledger.run_id = run_id
        return ledger

    def reset(self) -> None:
        """Clear every per-run collection, fingerprints included."""
        with self._lock:
            self._record_failures.clear()
        self._set(NODE_DETAILS_ATTR, [])
        self._set(QUALITY_RESULTS_ATTR, [])
        self._set(CODE_FINGERPRINTS_ATTR, {})
        self._set(INPUT_FINGERPRINTS_ATTR, {})
        self._set(OUTPUT_FINGERPRINTS_ATTR, {})
        reports = getattr(self._context, "quality_output_paths", None)
        if isinstance(reports, list):
            reports.clear()

    @property
    def run_id(self) -> Optional[str]:
        return cast(Optional[str], self._get(RUN_ID_ATTR, None))

    @run_id.setter
    def run_id(self, value: str) -> None:
        self._set(RUN_ID_ATTR, value)

    def record_node(
        self,
        name: str,
        status: str,
        duration_seconds: float = 0.0,
        outputs: Optional[List[str]] = None,
        error: Optional[str] = None,
        node_type: str = "batch",
        ml: Optional[Dict[str, Any]] = None,
        stream: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Append one node's outcome. Safe to call from worker threads."""
        from datetime import datetime, timezone

        record = {
            "name": name,
            "type": node_type,
            "status": status,
            "duration_seconds": round(float(duration_seconds), 3),
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "outputs": list(outputs or []),
            "error": redact_text(error),
        }
        if ml is not None:
            record["ml"] = ml
        if stream is not None:
            record["stream"] = stream
        with self._lock:
            if any(
                isinstance(r, dict) and r.get("name") == name
                for r in self._get(NODE_DETAILS_ATTR, []) or []
            ):
                return
            self._append(NODE_DETAILS_ATTR, record, what=f"node trace for '{name}'")

    @property
    def node_details(self) -> List[Dict[str, Any]]:
        """The recorded node outcomes, as a snapshot copy."""
        with self._lock:
            return list(self._get(NODE_DETAILS_ATTR, []) or [])

    def record_code(self, node: str, fingerprint: Dict[str, Any]) -> None:
        """Record the hash of the code one node ran. Idempotent per node."""
        try:
            with self._lock:
                bucket = self._get(CODE_FINGERPRINTS_ATTR, None)
                if bucket is None:
                    bucket = {}
                    self._write(CODE_FINGERPRINTS_ATTR, bucket)
                if not isinstance(bucket, dict):
                    raise TypeError(
                        f"ledger field '{CODE_FINGERPRINTS_ATTR}' holds "
                        f"{type(bucket).__name__}, not dict"
                    )
                bucket[node] = fingerprint
        except Exception as e:  # noqa: BLE001 — bookkeeping must never break a run
            self._note_failure(f"code fingerprint for '{node}'", e)

    @property
    def code_fingerprints(self) -> Dict[str, Any]:
        """The recorded per-node code hashes, as a snapshot copy."""
        with self._lock:
            return dict(self._get(CODE_FINGERPRINTS_ATTR, {}) or {})

    def record_quality(self, entry: Dict[str, Any]) -> None:
        """Append one quality summary (a node+phase outcome)."""
        node = entry.get("node", "?")
        self._append(QUALITY_RESULTS_ATTR, entry, what=f"quality summary for '{node}'")

    @property
    def quality_results(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._get(QUALITY_RESULTS_ATTR, []) or [])

    # ── Fingerprints (written by ducta.gate as IO happens) ───────────────────

    @property
    def input_fingerprints(self) -> Dict[str, Any]:
        return dict(self._get(INPUT_FINGERPRINTS_ATTR, {}) or {})

    @property
    def output_fingerprints(self) -> Dict[str, Any]:
        return dict(self._get(OUTPUT_FINGERPRINTS_ATTR, {}) or {})

    @property
    def previous_input_fingerprints(self) -> Dict[str, Any]:
        """Fingerprints from the last successful run, when the policy loads them."""
        return dict(self._get(PREVIOUS_INPUT_FINGERPRINTS_ATTR, {}) or {})

    @previous_input_fingerprints.setter
    def previous_input_fingerprints(self, value: Dict[str, Any]) -> None:
        self._set(PREVIOUS_INPUT_FINGERPRINTS_ATTR, value)

    # ── A worker process's evidence ──────────────────────────────────────────

    def worker_evidence(self) -> Dict[str, Any]:
        """What a ``run_in_process`` worker recorded, as plain picklable values."""
        with self._lock:
            return {
                "inputs": dict(self._get(INPUT_FINGERPRINTS_ATTR, {}) or {}),
                "outputs": dict(self._get(OUTPUT_FINGERPRINTS_ATTR, {}) or {}),
                "code": dict(self._get(CODE_FINGERPRINTS_ATTR, {}) or {}),
                "quality": list(self._get(QUALITY_RESULTS_ATTR, []) or []),
                "gaps": list(self._record_failures),
            }

    def adopt_worker_evidence(self, evidence: Dict[str, Any]) -> None:
        """Fold a worker's :meth:`worker_evidence` into this (the parent's) ledger.

        The worker read and wrote the datasets, hashed the code and ran the checks in
        its own process: without this the certificate had none of it for the node
        ("records no outputs — nothing to reproduce"), and a scoring node's failed
        drift check never reached ``retrain:``.
        """
        for attr, key in (
            (INPUT_FINGERPRINTS_ATTR, "inputs"),
            (OUTPUT_FINGERPRINTS_ATTR, "outputs"),
        ):
            found = evidence.get(key) or {}
            if not found:
                continue
            try:
                with self._lock:
                    bucket = self._get(attr, None)
                    if not isinstance(bucket, dict):
                        bucket = {}
                        self._write(attr, bucket)
                    bucket.update(found)
            except Exception as e:  # noqa: BLE001 — bookkeeping must never break a run
                self._note_failure(f"worker {key} fingerprints", e)
        for node, fingerprint in (evidence.get("code") or {}).items():
            self.record_code(node, fingerprint)
        for entry in evidence.get("quality") or []:
            self.record_quality(entry)
        for gap in evidence.get("gaps") or []:
            self.note_gap(f"in the worker process: {gap}")

    # ── Context access (dict- or attribute-shaped) ───────────────────────────

    def _get(self, attr: str, default: Any) -> Any:
        return get_context_value(self._context, attr, default)

    # ── Evidence completeness ────────────────────────────────────────────────

    @property
    def evidence_complete(self) -> bool:
        """False once any write to this ledger has failed.

        Recording stays best-effort — bookkeeping must never be the reason a
        pipeline fails — but "best-effort" and "silent" are different things.
        A certificate assembled from a ledger that dropped a node outcome is
        missing exactly what it exists to attest, so the certificate says so
        rather than looking indistinguishable from a complete one.
        """
        with self._lock:
            return not self._record_failures

    @property
    def record_failures(self) -> List[str]:
        """Human-readable descriptions of what failed to record, if anything."""
        with self._lock:
            return list(self._record_failures)

    def note_gap(self, reason: str) -> None:
        """Record that the run could not produce a piece of evidence it owed.

        Distinct from :meth:`_note_failure`, which is for the ledger failing to
        *write* something: this is for the run legitimately not having it — an
        output skipped because the node produced no rows, a node still running
        when the certificate was sealed. Either way the certificate must not
        claim to be complete.
        """
        with self._lock:
            if reason not in self._record_failures:
                self._record_failures.append(reason)
        logger.warning(
            "Run evidence incomplete — {reason}. The run certificate will be "
            "marked evidence_complete=false.",
            reason=reason,
        )

    def _note_failure(self, what: str, exc: Exception) -> None:
        with self._lock:
            self._record_failures.append(f"{what}: {exc}")
        logger.warning(
            "Run evidence incomplete — could not record {what}: {exc}. The run "
            "certificate will be marked evidence_complete=false.",
            what=what,
            exc=exc,
        )

    # ── Context access (dict- or attribute-shaped) ───────────────────────────

    def _write(self, attr: str, value: Any) -> None:
        """Write one attribute, leaving failure reporting to the caller."""
        set_context_value(self._context, attr, value)

    def _set(self, attr: str, value: Any) -> None:
        try:
            self._write(attr, value)
        except Exception as e:  # noqa: BLE001 — bookkeeping must never break a run
            self._note_failure(f"ledger field '{attr}'", e)

    def _append(self, attr: str, record: Dict[str, Any], *, what: str) -> None:
        try:
            with self._lock:
                bucket = self._get(attr, None)
                if bucket is None:
                    bucket = []
                    # `_write`, not `_set`: a failure here belongs to what the
                    # caller was recording ("node trace for 'a'"), which is the
                    # useful thing to read back out of `evidence_gaps` — not the
                    # attribute name the caller never mentioned.
                    self._write(attr, bucket)
                if isinstance(bucket, list):
                    bucket.append(record)
                else:
                    # The wire format is a plain context attribute, so anything
                    # can land in it. Appending used to silently no-op here.
                    raise TypeError(
                        f"ledger field '{attr}' holds {type(bucket).__name__}, not list"
                    )
        except Exception as e:  # noqa: BLE001
            self._note_failure(what, e)


#: Serializes ledger *creation* across every context — not the ledger's own
#: per-instance lock, which only protects that one instance's collections.
#: Without this, two threads racing to call ledger_for() on the same
#: context before either had cached one could each construct and setattr
#: their own RunLedger, so the isolation each instance's lock promises
#: never actually applied to both callers.
_ledger_creation_lock = threading.Lock()


#: Where the cached ledger lives on the context. A dict-shaped context stores it
#: under this key; an object stores it as this attribute.
LEDGER_ATTR = "run_ledger"


def _cached_ledger(context: Any) -> Optional["RunLedger"]:
    """The ledger already attached to *context*, if any."""
    if isinstance(context, dict):
        existing = context.get(LEDGER_ATTR)
    else:
        existing = getattr(context, LEDGER_ATTR, None)
    return existing if isinstance(existing, RunLedger) else None


def ledger_for(context: Any) -> RunLedger:
    """Return the run's ledger, creating (and caching) one if absent.

    Components deep in the execution path receive only the context, so this is
    how they reach the ledger without every constructor growing an argument.

    Dict-shaped contexts are cached too. They used to fall through both the
    ``getattr`` lookup and the ``setattr`` store (which raises on a dict and was
    swallowed), so every call built a *fresh* ledger — and ``_record_failures``
    lives per instance, so ``evidence_complete`` was permanently True and every
    evidence gap was discarded. That is the exact failure this class exists to
    prevent, on the one context shape where it silently did not apply.
    """
    existing = _cached_ledger(context)
    if existing is not None:
        return existing

    with _ledger_creation_lock:
        # Re-check: another thread may have created and cached one while
        # this one waited for the lock (double-checked locking, same
        # pattern as storage/base.py's get_storage_backend()).
        existing = _cached_ledger(context)
        if existing is not None:
            return existing

        ledger = RunLedger(context)
        try:
            if isinstance(context, dict):
                context[LEDGER_ATTR] = ledger
            else:
                setattr(context, LEDGER_ATTR, ledger)
        except Exception:  # noqa: BLE001 — a read-only context still gets a working ledger
            pass
        return ledger


__all__ = ["RunLedger", "ledger_for", "LEDGER_ATTR"]
