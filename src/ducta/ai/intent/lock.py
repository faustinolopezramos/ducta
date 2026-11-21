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

The lock: which intent, model and evidence produced the code that is on disk.

``intents/<name>.lock.json`` is written when compiled code is applied (or
verified again after a hand edit). Comparing it with the project tells whether
the code still answers the intent (:func:`intent_state`), without Spark and
without a model.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml  # type: ignore[import-untyped]

from ducta.ai.intent.spec import (
    INTENT_SUFFIX,
    INTENTS_DIR,
    intent_path,
    list_intents,
    lock_path,
    text_sha256,
)
from ducta.ai.store import atomic_write_text

LOCK_FORMAT = 1

IN_SYNC = "in_sync"
INTENT_CHANGED = "intent_changed"
CODE_EDITED = "code_edited"
SOURCE_CHANGED = "source_changed"
NOT_COMPILED = "not_compiled"
INVALID = "invalid"

#: What each state asks of the engineer.
NEXT_STEP = {
    IN_SYNC: "",
    INTENT_CHANGED: "ducta compile {name}",
    CODE_EDITED: "ducta compile --verify {name}",
    SOURCE_CHANGED: "ducta compile {name}",
    NOT_COMPILED: "ducta compile {name}",
    INVALID: "fix intents/{name}.intent.yaml",
}


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def file_sha(path: Path) -> Optional[str]:
    try:
        return text_sha256(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def intent_key_hashes(text: str) -> Dict[str, str]:
    """A hash per top-level key, so a stale lock can say *what* changed."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): _sha(v) for k, v in data.items()}


def catalog_hashes(root: Path, datasets: List[str]) -> Dict[str, Optional[str]]:
    """The hash of each dataset's catalog entry as written (None when it is gone)."""
    from ducta.setting.project.reader import read_project

    try:
        catalog = read_project(Path(root), expand=False).catalog or {}
    except Exception:  # noqa: BLE001 — a project that does not read has no entries
        catalog = {}
    return {ds: (_sha(catalog[ds]) if ds in catalog else None) for ds in datasets}


@dataclass
class Lock:
    name: str
    intent_sha256: str
    files: Dict[str, str]
    inputs: Dict[str, Dict[str, Any]]
    edited_by: str = "model"
    compiler: Optional[Dict[str, Any]] = None
    verified: Dict[str, Any] = field(default_factory=dict)
    intent_keys: Dict[str, str] = field(default_factory=dict)
    compiled_at: str = ""
    verified_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "format": LOCK_FORMAT,
            "intent": f"{INTENTS_DIR}/{self.name}{INTENT_SUFFIX}",
            "pipeline": self.name,
            "intent_sha256": self.intent_sha256,
            "intent_keys": self.intent_keys,
            "compiled_at": self.compiled_at,
            "verified_at": self.verified_at,
            "compiler": self.compiler,
            "edited_by": self.edited_by,
            "files": self.files,
            "inputs": self.inputs,
            "verified": self.verified,
        }

    @classmethod
    def from_dict(cls, name: str, data: Dict[str, Any]) -> "Lock":
        return cls(
            name=name,
            intent_sha256=str(data.get("intent_sha256") or ""),
            files={str(k): str(v) for k, v in (data.get("files") or {}).items()},
            inputs=dict(data.get("inputs") or {}),
            edited_by=str(data.get("edited_by") or "model"),
            compiler=data.get("compiler"),
            verified=dict(data.get("verified") or {}),
            intent_keys=dict(data.get("intent_keys") or {}),
            compiled_at=str(data.get("compiled_at") or ""),
            verified_at=str(data.get("verified_at") or ""),
        )

    def sha256(self) -> str:
        return _sha(self.to_dict())


def read_lock(root: Path, name: str) -> Optional[Lock]:
    path = lock_path(root, name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeDecodeError):
        return Lock(name=name, intent_sha256="", files={}, inputs={})
    if not isinstance(data, dict):
        return Lock(name=name, intent_sha256="", files={}, inputs={})
    return Lock.from_dict(name, data)


def write_lock(root: Path, lock: Lock) -> Path:
    path = lock_path(root, lock.name)
    atomic_write_text(path, json.dumps(lock.to_dict(), indent=2, sort_keys=False) + "\n")
    return path


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_lock(
    root: Path,
    name: str,
    *,
    intent_text: str,
    files: List[str],
    datasets: List[str],
    verified: Dict[str, Any],
    edited_by: str,
    compiler: Optional[Dict[str, Any]],
    observed_schemas: Optional[Dict[str, Dict[str, str]]] = None,
    previous: Optional[Lock] = None,
) -> Lock:
    """A lock for the files on disk now (their hashes are read here, not passed in)."""
    root = Path(root)
    hashes = catalog_hashes(root, datasets)
    observed = observed_schemas or {}
    stamp = now_iso()
    return Lock(
        name=name,
        intent_sha256=text_sha256(intent_text),
        intent_keys=intent_key_hashes(intent_text),
        files={rel: file_sha(root / rel) or "" for rel in files},
        inputs={
            ds: {"catalog_sha256": hashes.get(ds), "schema": observed.get(ds)} for ds in datasets
        },
        edited_by=edited_by,
        compiler=compiler if compiler is not None else (previous.compiler if previous else None),
        verified=verified,
        # Compiled is when a model wrote the code: a proof without one keeps that time.
        compiled_at=(previous.compiled_at if previous and compiler is None else stamp),
        verified_at=stamp,
    )


def relock_after_verify(
    root: Path,
    intent: Any,
    intent_text: str,
    *,
    verified: Dict[str, Any],
    observed_schemas: Optional[Dict[str, Dict[str, str]]] = None,
) -> "tuple[Lock, Optional[Lock], List[str]]":
    """Write the lock of code proved without a model (``compile --verify``).

    Code that changed since the last lock (or that never had one) was edited by
    a person: ``edited_by: human``. Returns ``(lock, previous lock, changed files)``.
    """
    from ducta.ai.intent.render import owned_files

    root = Path(root)
    previous = read_lock(root, intent.name)
    files = owned_files(root, intent)
    changed = [
        rel for rel in files if previous is None or file_sha(root / rel) != previous.files.get(rel)
    ]
    edited_by = "human" if previous is None or changed else previous.edited_by
    lock = build_lock(
        root,
        intent.name,
        intent_text=intent_text,
        files=files,
        datasets=list(intent.inputs.values()),
        verified=verified,
        edited_by=edited_by,
        compiler=None,
        observed_schemas=observed_schemas,
        previous=previous,
    )
    write_lock(root, lock)
    return lock, previous, changed


@dataclass
class IntentState:
    name: str
    state: str
    #: What changed since the lock, in words.
    details: List[str] = field(default_factory=list)
    pipeline: Optional[str] = None
    edited_by: Optional[str] = None
    verified: Dict[str, Any] = field(default_factory=dict)

    @property
    def in_sync(self) -> bool:
        return self.state == IN_SYNC

    @property
    def next_step(self) -> str:
        return NEXT_STEP.get(self.state, "").format(name=self.name)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "details": self.details,
            "pipeline": self.pipeline,
            "edited_by": self.edited_by,
            "verified": self.verified,
            "next_step": self.next_step,
        }


def intent_state(
    root: Path,
    name: str,
    *,
    observed_schemas: Optional[Dict[str, Dict[str, str]]] = None,
) -> IntentState:
    """Whether the code on disk still answers intent *name*, and if not, why.

    The first difference found decides the state, in this order: the intent,
    its sources, the code. *observed_schemas* (dataset → {column: type}) adds
    the sources' real schemas to the comparison (``intent status --deep``).
    """
    root = Path(root)
    lock = read_lock(root, name)
    path = intent_path(root, name)
    text: Optional[str]
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        text = None
    if lock is None:
        return IntentState(name, NOT_COMPILED, ["no lock: never compiled"])
    if not lock.intent_sha256:
        return IntentState(name, INVALID, [f"{lock_path(root, name).name} cannot be read"])
    state = IntentState(
        name, IN_SYNC, pipeline=name, edited_by=lock.edited_by, verified=lock.verified
    )
    if text is None:
        state.state, state.details = INTENT_CHANGED, ["the intent file is gone"]
        return state
    if text_sha256(text) != lock.intent_sha256:
        now = intent_key_hashes(text)
        keys = sorted(
            k for k in set(now) | set(lock.intent_keys) if now.get(k) != lock.intent_keys.get(k)
        )
        state.state = INTENT_CHANGED
        state.details = [", ".join(keys) if keys else "the intent text"]
        return state
    hashes = catalog_hashes(root, list(lock.inputs))
    changed_sources: List[str] = []
    for ds, recorded in lock.inputs.items():
        if hashes.get(ds) != (recorded or {}).get("catalog_sha256"):
            changed_sources.append(f"{ds}: catalog entry changed")
        then = (recorded or {}).get("schema")
        seen = (observed_schemas or {}).get(ds)
        if then and seen is not None and then != seen:
            changed_sources.append(f"{ds}: {_schema_change(then, seen)}")
    if changed_sources:
        state.state, state.details = SOURCE_CHANGED, changed_sources
        return state
    edited = [rel for rel, sha in lock.files.items() if file_sha(root / rel) != sha]
    if edited:
        state.state = CODE_EDITED
        state.details = [f"{rel} changed since it was verified" for rel in edited]
    return state


def _schema_change(then: Dict[str, str], now: Dict[str, str]) -> str:
    gone = sorted(set(then) - set(now))
    new = sorted(set(now) - set(then))
    retyped = sorted(c for c in set(then) & set(now) if then[c] != now[c])
    parts = []
    if gone:
        parts.append("column(s) gone: " + ", ".join(gone))
    if new:
        parts.append("new column(s): " + ", ".join(new))
    if retyped:
        parts.append("type changed: " + ", ".join(f"{c} {then[c]} → {now[c]}" for c in retyped))
    return "; ".join(parts) or "schema changed"


def project_states(root: Path) -> List[IntentState]:
    return [intent_state(root, name) for name in list_intents(root)]


def owned_paths(root: Path) -> Dict[str, str]:
    """Project-relative path → the intent whose code it is.

    An intent owns its pipeline file and its module (what ``ducta compile``
    writes), and whatever its lock records. Other AI tools leave them alone: the
    intent is changed and compiled again instead.
    """
    from ducta.ai.intent.render import code_folder

    root = Path(root)
    names = list_intents(root)
    if not names:
        return {}
    folder = code_folder(root)
    owned: Dict[str, str] = {}
    for name in names:
        owned[f"pipelines/{name}.yaml"] = name
        owned[f"{folder}/{name}.py"] = name
        lock = read_lock(root, name)
        for rel in lock.files if lock else {}:
            owned[rel] = name
    return owned


def owner_message(rel: str, name: str) -> str:
    return (
        f"{rel} is compiled from intents/{name}.intent.yaml: change the intent and run "
        f"`ducta compile {name}`, or edit the code by hand and run "
        f"`ducta compile --verify {name}`"
    )


def refuse_owned_pipeline(root: Path, pipeline: str) -> None:
    """Raise when *pipeline* was compiled from an intent (the AI tools that edit it stop here)."""
    if pipeline in list_intents(Path(root)):
        from ducta.ai.errors import AIConfigError

        raise AIConfigError(
            f"Pipeline {pipeline} is compiled from intents/{pipeline}.intent.yaml, so it is "
            f"not edited directly: change the intent and run `ducta compile {pipeline}` "
            f"(add a rule there for a new check), or edit the code by hand and run "
            f"`ducta compile --verify {pipeline}`"
        )


def lock_for_pipeline(root: Path, pipeline: str) -> Optional[Lock]:
    """The lock of the intent that compiled *pipeline*, if one did."""
    if pipeline not in list_intents(root):
        return None
    return read_lock(root, pipeline)
