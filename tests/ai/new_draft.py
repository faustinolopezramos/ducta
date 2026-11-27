"""A draft that adds a new pipeline (scope ``add``), for tests of the shared drafting machinery.

``ducta ai new`` drafts an intent since 0.4, so the product has no ``generate``
any more. What it ran is still Ducta's: the loop, the ``add`` scope, the path
rules, the review of added code, the catalog additions and ``apply_draft`` —
Architect's modules go through the same. These tests drive that machinery with
a fake model; :func:`generate` is the old entry point, kept here only for them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from ducta.ai.builder import BASE_PROMPT, default_assembler
from ducta.ai.context import MAX_CHARS, ProjectContext, build_context
from ducta.ai.draft_paths import where_code_goes
from ducta.ai.drafts import Attempt, Draft
from ducta.ai.errors import AIConfigError
from ducta.ai.loop import MIN_CONTEXT_CHARS, NEW, message_budget, run_loop, too_large
from ducta.ai.providers import LLMProvider

#: The system prompt of these drafts (the fake models do not read it).
TEST_PROMPT = BASE_PROMPT + "Rules:\n- Create a NEW pipeline file with NEW node names.\n"


def generate(
    root: Path,
    request: str,
    provider: LLMProvider,
    *,
    max_attempts: Optional[int] = None,
    on_attempt: Optional[Callable[[Attempt], None]] = None,
    context: Optional[ProjectContext] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Draft:
    """A validated draft of a new pipeline for *request* — or the last one, with its problems."""
    root = Path(root).resolve()
    if not request.strip():
        raise AIConfigError("Describe the pipeline to build")
    ctx = context or build_context(root)
    if ctx.config_error:
        raise AIConfigError(
            "The project does not validate now, so a draft could not be checked: "
            f"{ctx.config_error}. Fix it first (`ducta ai fix <pipeline>` can help)."
        )
    tail = f"\n\n{where_code_goes(root)}\n\n# Request\n{request.strip()}"
    room = MAX_CHARS
    budget = message_budget(provider.config, TEST_PROMPT)
    if budget is not None:
        room = min(room, budget - len(tail))
        if room < MIN_CONTEXT_CHARS:
            raise too_large(provider.config, MIN_CONTEXT_CHARS + len(tail))
    return run_loop(
        root,
        provider,
        system=TEST_PROMPT,
        first_message=ctx.render(room) + tail,
        scope=NEW,
        request=request.strip(),
        assembler=default_assembler(root, ctx, NEW),
        max_attempts=max_attempts,
        on_attempt=on_attempt,
        should_stop=should_stop,
    )
