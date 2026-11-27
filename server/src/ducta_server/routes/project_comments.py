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

Comment threads on a project.
Served under ``/projects`` by ``ducta_server.routes.projects``, which includes this router.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ducta_server.config import get_settings
from ducta_server.dependencies import (
    CurrentUserDep,
    require_permission,
)
from ducta_server.exceptions import http_error_on

if TYPE_CHECKING:
    from ducta_server.services.comments import LocalCommentStore

from ducta_server.routes._project_deps import ProjectServiceDep

router = APIRouter()

# ── Comments ─────────────────────────────────────────────


def _comment_store(svc: Any, project_id: str) -> "LocalCommentStore":
    from ducta_server.services.comments import LocalCommentStore

    return LocalCommentStore(svc.store(project_id).root)


def _author(user: Any, root: Path) -> str:
    """Who is commenting: the signed-in user, or — on a local server without
    accounts — the name git knows the developer by."""
    if get_settings().auth_enabled:
        return str(user.username)
    try:
        from git import Repo

        with Repo(root, search_parent_directories=True) as repo:
            return str(repo.config_reader().get_value("user", "name", user.username))
    except Exception:  # noqa: BLE001 — no repo, no name: the account name will do
        return str(user.username)


class CommentRequest(BaseModel):
    anchor: Dict[str, Any] = Field(
        description="{pipeline, node} for a node, or {file, line} for a line of code"
    )
    body: str = Field(min_length=1, max_length=10_000)


class ReplyRequest(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)


class ResolveRequest(BaseModel):
    resolved: bool = True


@router.get(
    "/{project_id}/comments",
    summary="Comment threads on the project's nodes and code",
    dependencies=[Depends(require_permission("project.read"))],
)
async def list_comments(
    project_id: str,
    svc: ProjectServiceDep,
    node: Optional[str] = None,
    pipeline: Optional[str] = None,
    file: Optional[str] = None,
    include_resolved: bool = True,
) -> Dict[str, Any]:
    threads = _comment_store(svc, project_id).list(node=node, pipeline=pipeline, file=file)
    if not include_resolved:
        threads = [t for t in threads if not t.resolved]
    return {"threads": [t.to_dict() for t in threads]}


@router.post(
    "/{project_id}/comments",
    summary="Start a comment thread on a node or a line of code",
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def add_comment(
    project_id: str, body: CommentRequest, svc: ProjectServiceDep, current_user: CurrentUserDep
) -> Dict[str, Any]:
    store = _comment_store(svc, project_id)
    with http_error_on(400, ValueError):
        thread = store.add(body.anchor, _author(current_user, store.dir.parent.parent), body.body)
    return thread.to_dict()


@router.post(
    "/{project_id}/comments/{thread_id}/replies",
    summary="Reply to a comment thread",
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def reply_to_comment(
    project_id: str,
    thread_id: str,
    body: ReplyRequest,
    svc: ProjectServiceDep,
    current_user: CurrentUserDep,
) -> Dict[str, Any]:
    from ducta_server.services.comments import CommentNotFound

    store = _comment_store(svc, project_id)
    try:
        with http_error_on(400, ValueError):
            thread = store.reply(
                thread_id, _author(current_user, store.dir.parent.parent), body.body
            )
    except CommentNotFound as e:
        raise HTTPException(status_code=404, detail="No such comment thread") from e
    return thread.to_dict()


@router.patch(
    "/{project_id}/comments/{thread_id}",
    summary="Resolve or reopen a comment thread",
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def resolve_comment(
    project_id: str,
    thread_id: str,
    body: ResolveRequest,
    svc: ProjectServiceDep,
    current_user: CurrentUserDep,
) -> Dict[str, Any]:
    from ducta_server.services.comments import CommentNotFound

    store = _comment_store(svc, project_id)
    try:
        thread = store.resolve(
            thread_id, _author(current_user, store.dir.parent.parent), body.resolved
        )
    except CommentNotFound as e:
        raise HTTPException(status_code=404, detail="No such comment thread") from e
    return thread.to_dict()


@router.delete(
    "/{project_id}/comments/{thread_id}",
    summary="Delete a comment thread (its author, or an admin)",
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def delete_comment(
    project_id: str, thread_id: str, svc: ProjectServiceDep, current_user: CurrentUserDep
) -> Dict[str, Any]:
    from ducta_server.services.comments import CommentNotFound

    store = _comment_store(svc, project_id)
    try:
        thread = store.get(thread_id)
    except CommentNotFound as e:
        raise HTTPException(status_code=404, detail="No such comment thread") from e
    me = _author(current_user, store.dir.parent.parent)
    if thread.author != me and "admin" not in (current_user.roles or []):
        raise HTTPException(status_code=403, detail="Only its author or an admin deletes a thread")
    store.delete(thread_id)
    return {"deleted": thread_id}
