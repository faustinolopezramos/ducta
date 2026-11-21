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

Asking for changes to a draft: :func:`revise`, for every kind that allows it.

The draft's conversation is continued (its prompt, its answer, the change
asked for) with the scope, prompt and assembler its kind gives
(:mod:`ducta.ai.kinds`), and the files it was made from must not have changed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from ducta.ai.context import refuse_credentials
from ducta.ai.drafts import Attempt, Draft, read_text, text_sha
from ducta.ai.errors import AIConfigError, AIConflictError
from ducta.ai.kinds import kind_of
from ducta.ai.loop import run_loop
from ducta.ai.providers import ChatMessage, LLMProvider


def revise(
    root: Path,
    draft: Draft,
    note: str,
    provider: LLMProvider,
    *,
    max_attempts: Optional[int] = None,
    on_attempt: Optional[Callable[[Attempt], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Draft:
    """A new draft that asks for *note* on top of *draft* — the same conversation, continued."""
    root = Path(root).resolve()
    if not note.strip():
        raise AIConfigError("Say what to change")
    if draft.applied_at:
        raise AIConflictError(f"Draft {draft.id} was already applied; draft a new one instead")
    kind = kind_of(draft.kind)
    if kind.revise_setup is None:
        raise AIConfigError(
            kind.not_revisable(draft)
            if kind.not_revisable
            else f"Draft {draft.id} cannot be revised"
        )
    if not draft.prompt or not draft.raw_answer:
        raise AIConfigError(f"Draft {draft.id} predates revisions; generate it again")
    scope, system, assembler, again = kind.revise_setup(root, draft)

    seen = draft.seen or {r: sha for r, sha in draft.base.items() if r in scope.editable}
    changed = sorted(rel for rel, sha in seen.items() if text_sha(read_text(root / rel)) != sha)
    if changed:
        raise AIConflictError(
            f"These files changed after draft {draft.id} was made: {', '.join(changed)}. "
            "Draft the fix again."
        )
    # A fix's (or an extension's) prompt holds its files whole and is re-sent as it
    # was made: drafted with a local model, a file may hold a credential this
    # provider must not get.
    if kind.resends_files:
        for rel in sorted(seen):
            refuse_credentials(rel, read_text(root / rel), provider)
    prior = [
        ChatMessage("assistant", draft.raw_answer),
        ChatMessage(
            "user",
            "# Change requested\n"
            + note.strip()
            + f"\n\nKeep everything else as it is, and {again}",
        ),
    ]
    revised = run_loop(
        root,
        provider,
        system=system,
        first_message=draft.prompt,
        scope=scope,
        request=f"{draft.request} — {note.strip()}",
        assembler=assembler,
        max_attempts=max_attempts,
        on_attempt=on_attempt,
        prior=prior,
        seen=seen,
        should_stop=should_stop,
        again=again,
    )
    revised.revision_of = draft.id
    revised.env = draft.env
    if kind.after_revise:
        revised = kind.after_revise(root, revised, assembler)
    return revised


__all__ = ["revise"]
