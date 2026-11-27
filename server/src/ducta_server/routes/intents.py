"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta-server.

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

A project's intents (ADR-0002): list them with their state, read one, prove its
code again without a model. Compiling one with a model is an AI job
(``POST …/ai/jobs`` with ``kind: intent_compile``).
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from ducta_server.dependencies import (
    CurrentUserDep,
    SourcePathDep,
    WorkspaceManagerDep,
    require_permission,
)
from ducta_server.routes.ai import _MAX_RUNNING as _MAX_AI_JOBS
from ducta_server.workspace.manager import WorkspaceManager

router = APIRouter(prefix="/projects", tags=["intents"])

#: Each proof is a child process with its own Spark JVM: as many at a time as AI
#: jobs run, the rest are told to retry.
_MAX_VERIFYING = _MAX_AI_JOBS
_VERIFYING = threading.BoundedSemaphore(_MAX_VERIFYING)


class IntentSummary(BaseModel):
    name: str
    #: ``in_sync``, ``intent_changed``, ``code_edited``, ``source_changed``, ``not_compiled``.
    state: str
    details: List[str] = Field(default_factory=list)
    next_step: str = ""
    edited_by: Optional[str] = None
    verified: Dict[str, Any] = Field(default_factory=dict)
    #: ``batch``, ``streaming`` or ``ml``: the pipeline type it compiles into.
    type: str = "batch"


class IntentColumn(BaseModel):
    name: str
    type: Optional[str] = None
    not_null: bool = False
    min: Optional[float] = None
    max: Optional[float] = None
    tolerance: Optional[float] = None
    in_grain: bool = False


class IntentExample(BaseModel):
    name: str
    rows_in: int
    rows_out: int


class IntentDetail(IntentSummary):
    want: str = ""
    inputs: Dict[str, str] = Field(default_factory=dict)
    #: A streaming intent: the stream it reads, and the tables it looks up.
    stream_source: Optional[str] = None
    lookups: Dict[str, str] = Field(default_factory=dict)
    output_mode: Optional[str] = None
    ml_stage: Optional[str] = None
    #: Input dataset → the intent that produces it (a hybrid flow's table, say).
    input_intents: Dict[str, str] = Field(default_factory=dict)
    produces: str = ""
    columns: List[IntentColumn] = Field(default_factory=list)
    rules: Dict[str, Any] = Field(default_factory=dict)
    examples: List[IntentExample] = Field(default_factory=list)
    #: Why the intent file does not read, when it does not.
    problems: List[str] = Field(default_factory=list)
    text: str = ""
    lock: Optional[Dict[str, Any]] = None
    files: List[str] = Field(default_factory=list)


def _project_dir(root: Path, project_id: str) -> Path:
    return WorkspaceManager(root).for_project(project_id).root


def _summary(state: Any, kind: str = "batch") -> IntentSummary:
    return IntentSummary(
        type=kind,
        name=state.name,
        state=state.state,
        details=list(state.details),
        next_step=state.next_step,
        edited_by=state.edited_by,
        verified=dict(state.verified or {}),
    )


@router.get(
    "/{project_id}/intents",
    response_model=List[IntentSummary],
    summary="List a project's intents and whether their code still answers them",
    dependencies=[Depends(require_permission("execution.read"))],
)
async def list_intents(
    project_id: str, source_path: SourcePathDep, manager: WorkspaceManagerDep
) -> List[IntentSummary]:
    from ducta.ai.intent.lock import project_states
    from ducta.ai.intent.spec import intent_type_of

    root = _project_dir(manager.root, project_id)

    def build() -> List[IntentSummary]:
        return [_summary(s, intent_type_of(root, s.name)) for s in project_states(root)]

    return await asyncio.to_thread(build)


@router.get(
    "/{project_id}/intents/{name}",
    response_model=IntentDetail,
    summary="Read one intent, its state and its lock",
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_intent(
    project_id: str, name: str, source_path: SourcePathDep, manager: WorkspaceManagerDep
) -> IntentDetail:
    from ducta.ai.intent.lock import intent_state, read_lock
    from ducta.ai.intent.spec import intent_producers, intent_type_of, load_intent, valid_name

    if not valid_name(name):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No intent '{name}'")
    root = _project_dir(manager.root, project_id)

    def build() -> IntentDetail:
        intent, problems, text = load_intent(root, name)
        if text is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No intent '{name}'")
        kind = intent_type_of(root, name)
        detail = IntentDetail(**_summary(intent_state(root, name), kind).model_dump(), text=text)
        detail.problems = problems
        lock = read_lock(root, name)
        if lock is not None:
            detail.lock = lock.to_dict()
            detail.files = list(lock.files)
        if intent is None:
            return detail
        detail.want = intent.want
        detail.inputs = dict(intent.inputs)
        if intent.is_stream:
            detail.stream_source = intent.source[1]
            detail.lookups = dict(intent.lookups)
            detail.output_mode = intent.output_mode
        detail.ml_stage = intent.ml_stage
        producers = intent_producers(root)
        detail.input_intents = {
            ds: producers[ds]
            for ds in intent.inputs.values()
            if ds in producers and producers[ds] != name
        }
        detail.produces = intent.produces
        detail.rules = dict(intent.rules)
        detail.columns = [
            IntentColumn(
                name=c.name,
                type=c.type,
                not_null=c.not_null,
                min=c.min,
                max=c.max,
                tolerance=c.tolerance,
                in_grain=c.name in intent.grain,
            )
            for c in intent.columns.values()
        ]
        detail.examples = [
            IntentExample(
                name=e.name, rows_in=sum(len(r) for r in e.given.values()), rows_out=len(e.expect)
            )
            for e in intent.examples
        ]
        return detail

    return await asyncio.to_thread(build)


@router.post(
    "/{project_id}/intents/{name}/verify",
    summary="Prove the intent's code on disk again, with no model, and update its lock",
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def verify_intent(
    project_id: str,
    name: str,
    source_path: SourcePathDep,
    manager: WorkspaceManagerDep,
    current_user: CurrentUserDep,
    env: str = Query("dev", description="Environment whose data the sample is read from"),
) -> Dict[str, Any]:
    """The code runs in a child process, as a run does, never in the server."""
    from ducta.ai.intent.spec import load_intent, valid_name
    from ducta.ai.intent.verify import run_verify
    from ducta_server.services.data_access import check_can_read_rows

    if not valid_name(name):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No intent '{name}'")
    root = _project_dir(manager.root, project_id)
    check_can_read_rows(current_user, env, root)
    intent, problems, text = await asyncio.to_thread(load_intent, root, name)
    if intent is None or text is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="; ".join(problems) or f"No intent '{name}'",
        )
    if not _VERIFYING.acquire(blocking=False):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"{_MAX_VERIFYING} intents are being verified already; try again in a moment",
        )
    try:
        result = await asyncio.to_thread(run_verify, root, name, env=env)
    finally:
        _VERIFYING.release()
    locked = False
    if result.ok:
        await asyncio.to_thread(_write_lock, root, intent, text, result)
        locked = True
    return {"result": result.to_dict(), "locked": locked}


def _write_lock(root: Path, intent: Any, text: str, result: Any) -> None:
    from ducta.ai.intent.lock import relock_after_verify
    from ducta.ai.intent.render import refresh_pipeline

    # The proof checks the intent's current rules; the pipeline must run them too.
    refresh_pipeline(root, intent)

    relock_after_verify(
        root,
        intent,
        text,
        verified=result.summary(),
        observed_schemas=result.observed_schemas,
    )
