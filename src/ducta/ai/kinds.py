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

What each kind of draft may do, in one place.

A draft's ``kind`` decides what it may touch when applied, how its errors are
judged then, what is checked or written around applying it, and how a revision
continues its conversation. :mod:`ducta.ai.apply` and :mod:`ducta.ai.revise`
ask the draft's :class:`DraftKind` in :data:`KINDS`, so a new kind is one entry
here, not an ``if/elif`` in each of them.

Every hook imports what it needs when called, so this module loads nothing of
the features it describes.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from ducta.ai.drafts import Draft
    from ducta.ai.loop import Assembled, ParsedAnswer, Scope

    #: ``(scope, system prompt, assembler, "answer again…")``.
    Setup = Tuple[Scope, str, Callable[[ParsedAnswer], Assembled], str]


@dataclass(frozen=True)
class DraftKind:
    name: str
    #: What a draft of this kind may touch, worked out again from the project.
    scope: Callable[[Path, "Draft"], "Scope"]
    #: How a revision continues the conversation; ``None``: see ``not_revisable``.
    revise_setup: Optional[Callable[[Path, "Draft"], "Setup"]]
    #: The scope its errors are judged with when applied (default: a new draft's).
    recheck_scope: Optional[Callable[[Path, "Draft"], "Scope"]] = None
    #: Why it is never applied as it is (a blueprint), or ``None``.
    not_applicable: Optional[Callable[["Draft"], str]] = None
    #: Why it cannot be revised, when ``revise_setup`` is ``None``.
    not_revisable: Optional[Callable[["Draft"], str]] = None
    #: Further reasons its files may not be written, asked even with ``force``.
    unwritable: Optional[Callable[[Path, "Draft"], List[str]]] = None
    #: Raises when it must not be applied now (its source changed since).
    before_apply: Optional[Callable[[Path, "Draft"], None]] = None
    #: What applying it also writes (an intent's lock).
    after_apply: Optional[Callable[[Path, "Draft"], None]] = None
    #: Completes a revision: ``(root, revised draft, assembler) -> draft``.
    after_revise: Optional[Callable[[Path, "Draft", Any], "Draft"]] = None
    #: Its prompt holds whole files: a revision re-checks them for credentials.
    resends_files: bool = False
    #: Why a file outside ``scope.editable`` is refused (proposal-like kinds).
    outside: Optional[Callable[[str, "Scope"], str]] = None
    #: It may write the files an intent owns (only an intent's own draft may).
    writes_intent_files: bool = False


# ── scopes ──────────────────────────────────────────────────────────────────


def _new_scope(root: Path, draft: "Draft") -> "Scope":
    from ducta.ai.loop import NEW

    return NEW


def _fix_scope(root: Path, draft: "Draft") -> "Scope":
    from ducta.ai.builder import fix_scope

    return fix_scope(root, draft.pipeline or "")


def _fix_recheck(root: Path, draft: "Draft") -> "Scope":
    from ducta.ai.loop import REWRITE, Scope

    editable = frozenset(rel for rel in draft.files if draft.base.get(rel))
    return Scope(access=REWRITE, editable=editable, draft_kind="fix", pipeline=draft.pipeline)


def _extend_scope(root: Path, draft: "Draft") -> "Scope":
    from ducta.ai.extend import extend_scope

    return extend_scope(root, draft.pipeline or "")


def _quality_scope(root: Path, draft: "Draft") -> "Scope":
    from ducta.ai.proposals import quality_home, quality_scope

    rel, _keys = quality_home(root, draft.pipeline or "", draft.target or "")
    return quality_scope(rel, draft.pipeline, draft.target)


def _docs_scope(root: Path, draft: "Draft") -> "Scope":
    from ducta.ai.context import is_yaml_file
    from ducta.ai.proposals import docs_scope
    from ducta.setting.project.loader import read_project

    # Any of the project's YAML catalog and pipeline files: which descriptions are
    # missing may have changed since the draft was made.
    located = read_project(root, expand=False)
    files = {*located.catalog_files.values(), *located.pipeline_files.values()}
    return docs_scope(f.relative_to(root).as_posix() for f in files if is_yaml_file(f.name))


def _intent_scope(root: Path, draft: "Draft") -> "Scope":
    from ducta.ai.intent.compile import intent_scope_for

    return intent_scope_for(root, draft.target or "")


def _spec_scope(root: Path, draft: "Draft") -> "Scope":
    from ducta.ai.intent.draft import spec_scope

    return spec_scope(root, draft)


# ── revisions ───────────────────────────────────────────────────────────────


def _fix_setup(root: Path, draft: "Draft") -> "Setup":
    from ducta.ai.builder import FIX_PROMPT, default_assembler
    from ducta.ai.context import build_context
    from ducta.ai.loop import AGAIN

    scope = _fix_scope(root, draft)
    return scope, FIX_PROMPT, default_assembler(root, build_context(root), scope), AGAIN


def _extend_setup(root: Path, draft: "Draft") -> "Setup":
    from ducta.ai.extend import extend_setup

    return extend_setup(root, draft)


def _proposal_setup(root: Path, draft: "Draft") -> "Setup":
    from ducta.ai.proposals import proposal_setup

    return proposal_setup(root, draft)


def _blueprint_setup(root: Path, draft: "Draft") -> "Setup":
    from ducta.ai.agents.architect.design import blueprint_setup

    return blueprint_setup(root, draft)


def _intent_setup(root: Path, draft: "Draft") -> "Setup":
    from ducta.ai.intent.compile import intent_setup

    return intent_setup(root, draft)


def _spec_setup(root: Path, draft: "Draft") -> "Setup":
    from ducta.ai.intent.draft import spec_setup

    return spec_setup(root, draft)


def _spec_after_revise(root: Path, revised: "Draft", assembler: Any) -> "Draft":
    from ducta.ai.intent.draft import finish_revision

    return finish_revision(root, revised, assembler)


def _quality_after_revise(root: Path, revised: "Draft", assembler: Any) -> "Draft":
    from ducta.ai.proposals import quality_evidence

    revised.evidence = quality_evidence(root, revised)
    return revised


def _intent_after_revise(root: Path, revised: "Draft", assembler: Any) -> "Draft":
    from ducta.ai.intent.compile import finish_revision

    return finish_revision(revised, assembler)


# ── applying ────────────────────────────────────────────────────────────────


def _extend_unwritable(root: Path, draft: "Draft") -> List[str]:
    from ducta.ai.extend import existing_changes

    # New nodes only: asked again of the files as they are, even with force.
    return existing_changes(root, draft.pipeline or "", draft.files)


def _intent_before_apply(root: Path, draft: "Draft") -> None:
    from ducta.ai.intent.compile import check_before_apply

    check_before_apply(root, draft)


def _intent_after_apply(root: Path, draft: "Draft") -> None:
    # Only proved code gets a lock: forced code stays "not compiled" (or "code
    # edited") until `ducta compile --verify` proves it.
    if (draft.verification or {}).get("ok"):
        from ducta.ai.intent.compile import write_lock_for

        write_lock_for(root, draft)


def _yaml_only(kind: str) -> Callable[[str, "Scope"], str]:
    return lambda rel, scope: f"{rel}: a {kind} draft only edits the project's YAML files"


def _spec_outside(rel: str, scope: "Scope") -> str:
    return (
        f"{rel}: a drafted intent writes only {', '.join(sorted(scope.editable))} "
        "(its intent file and its output's catalog entry)"
    )


def _intent_outside(rel: str, scope: "Scope") -> str:
    return f"{rel}: an intent draft only writes {', '.join(sorted(scope.editable))}"


KINDS: Dict[str, DraftKind] = {
    # ``ducta ai new`` drafts an intent since 0.4; a ``new`` draft from before
    # (pipeline files) can still be applied, not revised: its prompt is gone.
    "new": DraftKind(
        "new",
        _new_scope,
        None,
        not_revisable=lambda d: (
            f"Draft {d.id} is a `new` draft from before Ducta 0.4: `ducta ai new` now "
            "drafts an intent. Run `ducta ai new` again, or apply this draft as it is"
        ),
    ),
    "fix": DraftKind("fix", _fix_scope, _fix_setup, recheck_scope=_fix_recheck, resends_files=True),
    "extend": DraftKind(
        "extend",
        _extend_scope,
        _extend_setup,
        unwritable=_extend_unwritable,
        resends_files=True,
    ),
    "quality": DraftKind(
        "quality",
        _quality_scope,
        _proposal_setup,
        after_revise=_quality_after_revise,
        outside=_yaml_only("quality"),
    ),
    "docs": DraftKind("docs", _docs_scope, _proposal_setup, outside=_yaml_only("docs")),
    "blueprint": DraftKind(
        "blueprint",
        _new_scope,
        _blueprint_setup,
        # Its modules are stubs: what is applied is what `architect build` makes of it.
        not_applicable=lambda d: (
            f"Draft {d.id} is a blueprint: build it first (`ducta ai architect build "
            f"{d.id}`), then apply that draft"
        ),
    ),
    # Several new pipelines built module by module from a blueprint: there is no
    # one conversation to continue.
    "architect": DraftKind(
        "architect",
        _new_scope,
        None,
        not_revisable=lambda d: (
            f"Draft {d.id} was built from blueprint {d.target or '?'}: revise the "
            "blueprint (`ducta ai revise <blueprint>`), then build it again"
        ),
    ),
    "intent": DraftKind(
        "intent",
        _intent_scope,
        _intent_setup,
        recheck_scope=_intent_scope,
        before_apply=_intent_before_apply,
        after_apply=_intent_after_apply,
        after_revise=_intent_after_revise,
        outside=_intent_outside,
        writes_intent_files=True,
    ),
    # `ducta ai new`: the intent itself, drafted from a description (no code).
    "intent_spec": DraftKind(
        "intent_spec",
        _spec_scope,
        _spec_setup,
        recheck_scope=_spec_scope,
        after_revise=_spec_after_revise,
        outside=_spec_outside,
    ),
}


def kind_of(name: str) -> DraftKind:
    """The rules of drafts of kind *name*.

    An unknown kind (a draft made by another Ducta version, or an edited draft
    file) is refused rather than applied or revised under another kind's rules.
    """
    found = KINDS.get(name)
    if found is None:
        from ducta.ai.errors import AIConfigError

        raise AIConfigError(
            f"'{name}' is not a kind of draft this Ducta knows ({', '.join(KINDS)}); "
            "generate the draft again"
        )
    return found
