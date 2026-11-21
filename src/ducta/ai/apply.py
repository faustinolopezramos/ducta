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

Writing a draft into the project: :func:`apply_draft`, for every kind of draft.

What a draft may touch is worked out again from the project as it is now
(:mod:`ducta.ai.kinds`), never taken from the draft file, which anyone could
edit; files changed since the draft was made are refused; and unless forced,
the draft must still validate. Every file is staged before any is replaced.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from ducta.ai.context import is_yaml_file
from ducta.ai.draft_paths import check_path, outside_project
from ducta.ai.drafts import Draft, drafts_dir, read_text, save_draft, text_sha
from ducta.ai.errors import AIConfigError, AIConflictError, AIEnvironmentError
from ducta.ai.kinds import kind_of
from ducta.ai.loop import LISTED, NEW, describe_problem, judge_problems, problem_key, validate_files
from ducta.ai.store import now
from ducta.setting.project.loader import CATALOG_DIR, catalog_location


def apply_draft(root: Path, draft: Draft, *, force: bool = False) -> List[str]:
    """Write *draft*'s files, refusing if any changed since the draft was made.

    Unless *force*, the draft must also validate against the project as it is
    now: other files may have changed since (a node or dataset of the same name).
    """
    root = Path(root).resolve()
    kind = kind_of(draft.kind)
    if draft.applied_at:
        raise AIConflictError(f"Draft {draft.id} was already applied at {draft.applied_at}")
    if kind.not_applicable:
        raise AIConflictError(kind.not_applicable(draft))
    # The draft is a file on disk anyone could edit: hold its paths to the rules
    # a draft of its kind was made under, rather than trust them.
    unsafe = unwritable(root, draft)
    if not unsafe and kind.unwritable:
        unsafe = kind.unwritable(root, draft)
    if unsafe:
        raise AIConflictError(f"Draft {draft.id} cannot be applied: {'; '.join(unsafe[:5])}")
    if kind.before_apply:
        kind.before_apply(root, draft)
    changed = [rel for rel, sha in draft.base.items() if text_sha(read_text(root / rel)) != sha]
    if changed:
        raise AIConflictError(
            f"These files changed after the draft was made: {', '.join(changed)}. "
            "Generate it again."
        )
    if not force:
        if not draft.ok:
            raise AIConfigError("The draft does not validate; force it to write it anyway")
        blocking = _recheck(root, draft)
        if blocking:
            raise AIConfigError(
                "The draft no longer validates against the project as it is now: "
                + "; ".join(describe_problem(p) for p in blocking[:5])
                + ". Revise it or generate it again (or force it)."
            )
    # Every file is written in full before any is replaced, so a failure (a full
    # disk, a read-only folder) leaves the project as it was.
    staged: List[Tuple[Path, Path]] = []
    try:
        for rel, text in draft.files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.{draft.id}.tmp")
            staged.append((tmp, target))
            tmp.write_text(text, encoding="utf-8")
            if target.exists():
                shutil.copymode(target, tmp)
    except OSError as e:
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        raise AIEnvironmentError(f"Could not write draft {draft.id}: {e}", cause=e) from e
    try:
        for tmp, target in staged:
            os.replace(tmp, target)
    except OSError as e:
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        raise AIEnvironmentError(f"Could not write draft {draft.id}: {e}", cause=e) from e
    draft.applied_at = now()
    if (drafts_dir(root) / f"{draft.id}.json").exists():
        save_draft(root, draft)
    if kind.after_apply:
        kind.after_apply(root, draft)
    return list(draft.files)


def _is_catalog_target(root: Path, rel: str) -> bool:
    """Whether *rel* is where :func:`catalog_with` puts new catalog entries."""
    location = catalog_location(root)
    if location.is_dir() or location.name == CATALOG_DIR:
        p = PurePosixPath(rel)
        return len(p.parts) == 2 and p.parts[0] == CATALOG_DIR and is_yaml_file(rel)
    try:
        return rel == location.relative_to(root).as_posix()
    except ValueError:
        return False


def unwritable(root: Path, draft: Draft) -> List[str]:
    """Why each of *draft*'s files may not be written, if any may not."""
    try:
        scope = kind_of(draft.kind).scope(root, draft)
    except Exception as e:  # noqa: BLE001 — the pipeline is gone, the project does not load
        return [f"what it may change cannot be worked out now ({e})"]
    out: List[str] = []
    owned: Dict[str, str] = {}
    if not kind_of(draft.kind).writes_intent_files:
        from ducta.ai.intent.lock import owned_paths

        owned = owned_paths(root)
    for rel in draft.files:
        why: Optional[str]
        if rel in owned:
            from ducta.ai.intent.lock import owner_message

            why = owner_message(rel, owned[rel])
        elif rel not in draft.base:
            # Without it, "changed since the draft was made" cannot be checked.
            why = f"{rel}: the draft does not record the file it was made from"
        elif scope.access == LISTED:
            refuse = kind_of(draft.kind).outside
            why = outside_project(root, rel) or (
                None
                if rel in scope.editable
                else refuse(rel, scope)
                if refuse
                else f"{rel}: a {draft.kind} draft may not write it"
            )
        elif _is_catalog_target(root, rel):
            why = outside_project(root, rel)
        else:
            why = check_path(root, rel, scope)
        if why:
            out.append(why)
    return out


def _recheck(root: Path, draft: Draft) -> List[Dict[str, Any]]:
    """The errors *draft* is responsible for, judged now."""
    recheck = kind_of(draft.kind).recheck_scope
    scope = recheck(root, draft) if recheck else NEW
    baseline = {problem_key(p) for p in validate_files(root, {}) if p.get("severity") == "error"}
    return judge_problems(validate_files(root, draft.files), baseline, scope)


__all__ = ["apply_draft", "unwritable"]
