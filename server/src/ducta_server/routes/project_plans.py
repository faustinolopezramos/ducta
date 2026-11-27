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

Plans before a run: deep preflight, the stream plan and the ML plan.
Served under ``/projects`` by ``ducta_server.routes.projects``, which includes this router.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ducta_server.dependencies import (
    WorkspaceManagerDep,
    require_permission,
)
from ducta_server.exceptions import http_error_on
from ducta_server.models.problems import ProblemModel, problem_models
from ducta_server.utils.validators import validate_environment_name
from ducta_server.workspace.manager import WorkspaceManager
from ducta_server.workspace.preflight import (
    run_deep_preflight,
    run_stream_plan,
)

if TYPE_CHECKING:
    pass

from ducta_server.routes._project_deps import ProjectServiceDep

router = APIRouter()

# ── Deep preflight ────────────────────────────────────────


class PreflightResponse(BaseModel):
    """Structured result of the deep preflight (same checks as `ducta config validate`)."""

    ok: bool = Field(description="True when no blocking errors were found")
    pipeline: str
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    problems: list[ProblemModel] = Field(
        default_factory=list,
        description="errors then warnings, each split into file, line, node, dataset and fix",
    )


@router.post(
    "/{project_id}/pipelines/{name}/preflight",
    response_model=PreflightResponse,
    summary="Deep-validate a pipeline before running it",
    description=(
        "Runs the same preflight as `ducta config validate`: imports every node "
        "function and checks its signature, validates I/O catalog keys, intermediate "
        "registration and DAG cycles, in a fresh subprocess so the API process stays "
        "clean. Importing a module runs its top-level code, so this needs the same "
        "permission as running the pipeline."
    ),
    dependencies=[Depends(require_permission("pipeline.execute"))],
)
async def preflight_project_pipeline(
    project_id: str,
    name: str,
    manager: WorkspaceManagerDep,
    svc: ProjectServiceDep,
    env: str = "base",
) -> PreflightResponse:
    svc.get_pipeline(project_id, name)
    _check_subprocess_env(manager, env)

    exec_source = manager.for_project(project_id).root
    result = await asyncio.to_thread(run_deep_preflight, exec_source, name, env)
    problems = problem_models(result.get("errors", []), result.get("warnings", []), "preflight")
    return PreflightResponse(pipeline=name, problems=problems, **result)


def _check_subprocess_env(manager: WorkspaceManager, env: str) -> None:
    """Defense in depth: `env` reaches a subprocess snippet. Validate its shape and, when
    the workspace declares environments, that it is a known one."""
    with http_error_on(400):
        validate_environment_name(env)
    try:
        known_envs = manager.list_environments()
    except Exception:  # noqa: BLE001 — falls back: answered as an error, the server keeps serving
        known_envs = []
    if known_envs and env not in known_envs and env != "base":
        raise HTTPException(
            status_code=400,
            detail=f"Unknown environment '{env}'. Available: {', '.join(sorted(known_envs))}.",
        )


# ── Stream plan ───────────────────────────────────────────


class StreamPlanIssue(BaseModel):
    level: str = Field(description="error | warning")
    text: str


class StreamPlanNode(BaseModel):
    name: str
    source: str
    sink: str
    trigger: str
    output_mode: str
    checkpoint: Optional[str] = None
    after: List[str] = Field(default_factory=list)
    transform: Optional[str] = None
    quarantine: Optional[str] = None
    quality: Optional[str] = None
    issues: List[StreamPlanIssue] = Field(default_factory=list)


class StreamPlanResponse(BaseModel):
    """What a streaming pipeline would do, without starting it (`ducta stream plan`)."""

    pipeline: str
    env: Optional[str] = None
    ok: bool = Field(description="True when nothing would stop the stream from starting")
    nodes: List[StreamPlanNode] = Field(default_factory=list)
    issues: List[StreamPlanIssue] = Field(
        default_factory=list, description="Problems not tied to one node"
    )


@router.post(
    "/{project_id}/pipelines/{name}/stream-plan",
    response_model=StreamPlanResponse,
    summary="What a streaming pipeline would do, without starting it",
    description=(
        "Per node: what it reads and writes, how often it fires, where its checkpoint "
        "will be, and what would stop it (a transform that is not registered, a source "
        "path that does not exist, two nodes sharing a checkpoint). Starts no Spark. "
        "Importing the transform modules runs their top-level code, in a fresh "
        "subprocess, so this needs the same permission as running the pipeline."
    ),
    dependencies=[Depends(require_permission("pipeline.execute"))],
)
async def stream_plan(
    project_id: str,
    name: str,
    manager: WorkspaceManagerDep,
    svc: ProjectServiceDep,
    env: str = "base",
) -> StreamPlanResponse:
    svc.get_pipeline(project_id, name)
    _check_subprocess_env(manager, env)
    exec_source = manager.for_project(project_id).root
    result = await asyncio.to_thread(run_stream_plan, exec_source, name, env)
    return StreamPlanResponse.model_validate(result)


# ── ML plan ───────────────────────────────────────────────


class MLPlanResponse(BaseModel):
    """What each ML node of a pipeline will be given (`ducta config show --ml`)."""

    pipeline: str
    env: str
    type: Optional[str] = None
    split_enforcement: Optional[str] = None
    split: Optional[Dict[str, Any]] = None
    hyperparams_config: Optional[Any] = None
    nodes: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


@router.get(
    "/{project_id}/pipelines/{name}/ml-plan",
    response_model=MLPlanResponse,
    summary="What each ML node of a pipeline will be given",
    description=(
        "Per node: its ML stage, the train/test split it receives and where it was "
        "declared, whether it must apply it, its merged hyperparameters and model version — "
        "resolved as the engine resolves them. A serving node's `model_resolution` is the "
        "registered version its stage names right now. Reads configuration and registry "
        "metadata only; no project code is imported. A pipeline without ML returns no nodes."
    ),
    dependencies=[Depends(require_permission("pipeline.read"))],
)
async def ml_plan_project_pipeline(
    project_id: str,
    name: str,
    manager: WorkspaceManagerDep,
    svc: ProjectServiceDep,
    env: str = "base",
) -> MLPlanResponse:
    from ducta.setting.project.inspect import ml_plan
    from ducta.setting.project.loader import ProjectConfigError

    svc.get_pipeline(project_id, name)  # 404 for an unknown project or pipeline
    with http_error_on(400):
        validate_environment_name(env)
    root = manager.for_project(project_id).root
    try:
        plan = ml_plan(root, None if env == "base" else env, name)
    except ProjectConfigError as e:
        raise HTTPException(status_code=400, detail={"problems": e.problems}) from e
    entry = plan.get(name, {})
    nodes = entry.get("nodes") or {}
    if any(item.get("model") for item in nodes.values()):
        from ducta_server.routes.mlops import resolve_served_models

        resolve_served_models(
            nodes, manager.root, None if env == "base" else env, project=project_id
        )
    return MLPlanResponse(pipeline=name, env=env, **entry)
