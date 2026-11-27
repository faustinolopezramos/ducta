"""`ducta ai new` drafts an intent; old `new` drafts cannot be revised.

AI adoption review (2026-11-26): what a streaming intent promises, where its code goes,
how its proof fails, and the end of the old ``ai new`` drafts.
"""

from __future__ import annotations

import pytest

from .conftest import make_project


def test_a_new_draft_from_before_0_4_cannot_be_revised_and_says_why(tmp_path):
    from ducta.ai.drafts import Draft
    from ducta.ai.errors import AIConfigError
    from ducta.ai.revise import revise

    make_project(tmp_path)
    old = Draft(
        id="d1",
        request="totals",
        provider="ollama",
        model="m",
        created_at="2026-10-01T00:00:00Z",
        ok=True,
        files={},
        base={},
        problems=[],
        kind="new",
    )
    with pytest.raises(AIConfigError, match=r"before Ducta 0\.4.*ducta ai new"):
        revise(tmp_path, old, "rename it", provider=None)  # type: ignore[arg-type]


def test_the_builder_has_no_new_pipeline_entry_point_any_more():
    import ducta.ai.builder as builder

    assert not hasattr(builder, "generate")
    assert not hasattr(builder, "SYSTEM_PROMPT")
