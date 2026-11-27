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

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ducta.project_store.errors import NodeNotFoundError
from ducta_server.config import get_settings
from ducta_server.dependencies import (
    CurrentUserDep,
    ExecutionManagerDep,
    NodeServiceDep,
    WorkspaceManagerDep,
    require_permission,
)
from ducta_server.exceptions import http_error_on
from ducta_server.models.dataset import DatasetListResponse
from ducta_server.models.execution import (
    ExecuteRequest,
    ExecutionResponse,
    ExecutionStatus,
    SweepRequest,
    SweepResponse,
)
from ducta_server.models.node_schema import PipelineNodeSchemaResponse, PipelineNodesSchemaResponse
from ducta_server.models.problems import ProblemModel
from ducta_server.models.project import (
    ImportProjectRequest,
    ProjectCreateRequest,
    ProjectListResponse,
    ProjectResponse,
    ProjectUpdateRequest,
)
from ducta_server.models.spec import PipelineSpec, pipeline_node_names, validate_pipeline

# Shared with the project_* route modules (ai.py and sentinel.py import ProjectServiceDep here).
from ducta_server.routes._project_deps import (  # noqa: F401 — the _svc factories are dependency_overrides keys
    DatasetServiceDep,
    ProjectServiceDep,
    _dataset_svc,
    _project_svc,
)
from ducta_server.services.dependency_graph import DependencyEdge, build_dependency_graph
from ducta_server.services.node_schema_service import NodeSchemaService
from ducta_server.services.project import ProjectService
from ducta_server.utils.validators import validate_environment_name, validate_identifier
from ducta_server.workspace.manager import WorkspaceManager
from ducta_server.workspace.preflight import (
    PreflightValidator,
)

if TYPE_CHECKING:
    pass

router = APIRouter(prefix="/projects", tags=["Projects"])


# ═══════════════════════════════════════════════════════════
# PROJECT CRUD
# ═══════════════════════════════════════════════════════════


@router.get(
    "",
    response_model=ProjectListResponse,
    dependencies=[Depends(require_permission("project.read"))],
)
async def list_projects(
    svc: ProjectServiceDep,
    skip: int = 0,
    limit: int = 50,
) -> ProjectListResponse:
    return svc.list_projects_paginated(skip=skip, limit=limit)


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=201,
    dependencies=[Depends(require_permission("project.write"))],
)
async def create_project(body: ProjectCreateRequest, svc: ProjectServiceDep) -> ProjectResponse:
    return svc.create_project(body)


@router.post(
    "/import",
    response_model=ProjectResponse,
    dependencies=[Depends(require_permission("project.write"))],
)
async def import_project(body: ImportProjectRequest, svc: ProjectServiceDep) -> ProjectResponse:
    return svc.import_project(body)


@router.get(
    "/{project_id}",
    response_model=ProjectResponse,
    dependencies=[Depends(require_permission("project.read"))],
)
async def get_project(project_id: str, svc: ProjectServiceDep) -> ProjectResponse:
    return svc.get_project(project_id)


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    dependencies=[Depends(require_permission("project.write"))],
)
async def update_project(
    project_id: str, body: ProjectUpdateRequest, svc: ProjectServiceDep
) -> ProjectResponse:
    return svc.update_project(project_id, body)


@router.delete(
    "/{project_id}", status_code=204, dependencies=[Depends(require_permission("project.write"))]
)
async def delete_project(project_id: str, svc: ProjectServiceDep, force: bool = False) -> None:
    svc.delete_project(project_id, force=force)


@router.get(
    "/{project_id}/schema",
    summary="JSON Schema of the project's files",
    description=(
        "The format-2 JSON Schema (`ducta.yaml`, catalog entries, pipeline files, "
        "quality profiles) — what `.ducta/schema/*.json` holds — for editor completion "
        "and client-side validation."
    ),
    dependencies=[Depends(require_permission("project.read"))],
)
async def get_project_schema(project_id: str, svc: ProjectServiceDep) -> Dict[str, Any]:
    from ducta.setting.project.schema import json_schema

    svc.get_project(project_id)  # 404 for an unknown project
    return json_schema()


# ═══════════════════════════════════════════════════════════
# PIPELINE CRUD (nested under project)
# ═══════════════════════════════════════════════════════════


class ProjectPipelineResponse(BaseModel):
    name: str
    spec: PipelineSpec = Field(
        description="Pipeline specification. Documented fields mirror the runtime "
        "schema; unknown keys are preserved verbatim so the YAML round-trip is lossless."
    )
    project_id: str
    commit_sha: Optional[str] = Field(
        default=None,
        description="Version token of the project's pipelines/ directory right after "
        "this write (a content hash; saving does not commit) — pass it back as "
        "`expected_sha` on the next update/delete to detect a concurrent edit "
        "instead of silently overwriting it.",
    )


class ProjectPipelinesListResponse(BaseModel):
    project_id: str
    pipelines: Dict[str, PipelineSpec] = Field(description="Pipeline name → specification")
    count: int
    commit_sha: Optional[str] = Field(
        default=None,
        description="Version token (content hash) of this project's pipelines/ "
        "directory as a whole, so OCC is project-scoped, not per-pipeline. Pass "
        "back as `expected_sha` on update/delete.",
    )


class ProjectPipelineCreateRequest(BaseModel):
    name: str = Field(description="Pipeline identifier")
    spec: Dict[str, Any] = Field(description="Pipeline specification")


class ProjectPipelineUpdateRequest(BaseModel):
    spec: Dict[str, Any] = Field(description="Pipeline specification")
    expected_sha: Optional[str] = Field(
        default=None,
        description="Version token the caller last saw (from a previous "
        "ProjectPipelineResponse.commit_sha). If the pipelines changed since, "
        "the update is rejected with 409 instead of overwriting it.",
    )


@router.get(
    "/{project_id}/pipelines",
    response_model=ProjectPipelinesListResponse,
    dependencies=[Depends(require_permission("pipeline.read"))],
)
async def list_project_pipelines(
    project_id: str, svc: ProjectServiceDep
) -> ProjectPipelinesListResponse:
    pipelines = svc.list_project_pipelines(project_id)
    return ProjectPipelinesListResponse(
        project_id=project_id,
        pipelines=pipelines,
        count=len(pipelines),
        commit_sha=svc.get_pipelines_commit_sha(project_id),
    )


# ═══════════════════════════════════════════════════════════
# DEPENDENCY GRAPH
# ═══════════════════════════════════════════════════════════


class ProjectDependenciesResponse(BaseModel):
    project_id: str
    pipelines: Dict[str, List[str]] = Field(description="Pipeline name → node names")
    edges: List[DependencyEdge]


@router.get(
    "/{project_id}/dependencies",
    response_model=ProjectDependenciesResponse,
    dependencies=[Depends(require_permission("pipeline.read"))],
    summary="Dependency graph across the project's pipelines (explicit deps + shared datasets)",
)
async def get_project_dependencies(
    project_id: str, svc: ProjectServiceDep, node_svc: NodeServiceDep
) -> ProjectDependenciesResponse:
    pipelines, edges = build_dependency_graph(
        svc.list_project_pipelines(project_id), node_svc.list_nodes()
    )
    return ProjectDependenciesResponse(project_id=project_id, pipelines=pipelines, edges=edges)


# ═══════════════════════════════════════════════════════════
# DATASET REGISTRY
# ═══════════════════════════════════════════════════════════


@router.get(
    "/{project_id}/datasets",
    response_model=DatasetListResponse,
    dependencies=[Depends(require_permission("pipeline.read"))],
    summary="Datasets referenced by a project's pipelines, with their wiring resolved",
    description=(
        "A node declares its I/O as reference names into `input_config` / "
        "`output_config`; this resolves those references and returns the dataset "
        "as a first-class resource — format, filepath, write mode, schema, plus "
        "the node that produces it and every node that consumes it (possibly in "
        "another pipeline of the same project).\n\n"
        "A field is `null` when the registry does not declare it, and "
        "`declared_in` is empty when the reference is dangling. Those are "
        "answers, not gaps to paper over with a default."
    ),
)
async def list_project_datasets(
    project_id: str, svc: ProjectServiceDep, dataset_svc: DatasetServiceDep
) -> DatasetListResponse:
    svc.get_project(project_id)
    return dataset_svc.list_for_project(project_id)


@router.post(
    "/{project_id}/pipelines",
    response_model=ProjectPipelineResponse,
    status_code=201,
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def create_project_pipeline(
    project_id: str,
    body: ProjectPipelineCreateRequest,
    svc: ProjectServiceDep,
    node_svc: NodeServiceDep,
) -> ProjectPipelineResponse:
    svc.get_project(project_id)
    validate_pipeline(body.name, body.spec, node_svc.list_nodes())
    commit_sha = svc.save_project_pipeline(project_id, body.name, body.spec)
    return ProjectPipelineResponse(
        name=body.name,
        spec=PipelineSpec.model_validate(body.spec),
        project_id=project_id,
        commit_sha=commit_sha or None,
    )


@router.get(
    "/{project_id}/pipelines/{name}",
    response_model=ProjectPipelineResponse,
    dependencies=[Depends(require_permission("pipeline.read"))],
)
async def get_project_pipeline(
    project_id: str, name: str, svc: ProjectServiceDep
) -> ProjectPipelineResponse:
    spec = svc.get_pipeline(project_id, name)
    return ProjectPipelineResponse(
        name=name,
        spec=PipelineSpec.model_validate(spec),
        project_id=project_id,
        commit_sha=svc.get_pipelines_commit_sha(project_id),
    )


@router.put(
    "/{project_id}/pipelines/{name}",
    response_model=ProjectPipelineResponse,
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def update_project_pipeline(
    project_id: str,
    name: str,
    body: ProjectPipelineUpdateRequest,
    svc: ProjectServiceDep,
    node_svc: NodeServiceDep,
) -> ProjectPipelineResponse:
    svc.get_project(project_id)
    validate_pipeline(name, body.spec, node_svc.list_nodes())
    # A stale `expected_sha` raises ConcurrencyError (409) rather than
    # silently overwriting a concurrent edit.
    commit_sha = svc.save_project_pipeline(
        project_id, name, body.spec, expected_sha=body.expected_sha
    )
    return ProjectPipelineResponse(
        name=name,
        spec=PipelineSpec.model_validate(body.spec),
        project_id=project_id,
        commit_sha=commit_sha or None,
    )


@router.delete(
    "/{project_id}/pipelines/{name}",
    status_code=204,
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def delete_project_pipeline(
    project_id: str,
    name: str,
    svc: ProjectServiceDep,
    expected_sha: Optional[str] = Query(
        default=None,
        description="Version token the caller last saw. If the pipelines changed "
        "since, the delete is rejected with 409 instead of dropping it blind.",
    ),
) -> None:
    svc.get_project(project_id)
    # 404 when the pipeline is absent; 409 on a stale `expected_sha`.
    svc.delete_project_pipeline(project_id, name, expected_sha=expected_sha)


# ── A pipeline file as text; validating drafts ───────────


class PipelineSourceResponse(BaseModel):
    pipeline: str
    file: str = Field(description="Relative to the project root")
    workspace_file: str = Field(description="Relative to the workspace root")
    content: str
    version: str = Field(description="Pass back as `expected_version` to detect a concurrent edit")


class PipelineSourceUpdate(BaseModel):
    content: str = Field(max_length=5 * 1024 * 1024)
    expected_version: Optional[str] = None


class ValidateRequest(BaseModel):
    files: Dict[str, str] = Field(
        default_factory=dict,
        description="Unsaved edits: project-relative path → full text. Validated as if saved.",
    )


class ValidateResponse(BaseModel):
    ok: bool = Field(description="No errors (warnings allowed)")
    problems: List[ProblemModel]


def _pipeline_file(svc: ProjectService, project_id: str, name: str) -> Path:
    """The file itself — found without loading the project, so a project whose
    configuration is broken can still be opened and fixed."""
    from ducta.project_store.errors import PipelineNotFoundError

    with http_error_on(400):
        validate_identifier(name, field="pipeline")
    path = svc.store(project_id).pipeline_path(name)
    if not path.is_file():
        raise PipelineNotFoundError(f"Pipeline '{name}' not found", detail={"pipeline": name})
    return path


def _relative(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(Path(base).resolve()).as_posix()
    except ValueError:
        return path.as_posix()


@router.get(
    "/{project_id}/pipelines/{name}/source",
    response_model=PipelineSourceResponse,
    summary="A pipeline's file, as written",
    description="The YAML file itself — comments and order included — for editing as text.",
    dependencies=[Depends(require_permission("pipeline.read"))],
)
async def get_pipeline_source(
    project_id: str, name: str, svc: ProjectServiceDep
) -> PipelineSourceResponse:
    from ducta.project_store.fileops import content_version

    path = _pipeline_file(svc, project_id, name)
    store = svc.store(project_id)
    return PipelineSourceResponse(
        pipeline=name,
        file=_relative(path, store.root),
        workspace_file=_relative(path, svc.workspace_path),
        content=path.read_text(encoding="utf-8") if path.exists() else "",
        version=content_version(path),
    )


@router.put(
    "/{project_id}/pipelines/{name}/source",
    response_model=PipelineSourceResponse,
    summary="Replace a pipeline's file",
    description=(
        "Written as given, kept only if the whole project still validates in every "
        "environment (400 with the problems otherwise; the file is restored). Not committed."
    ),
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def put_pipeline_source(
    project_id: str, name: str, body: PipelineSourceUpdate, svc: ProjectServiceDep
) -> PipelineSourceResponse:
    path = _pipeline_file(svc, project_id, name)
    store = svc.store(project_id)
    version = await asyncio.to_thread(store.write_text, path, body.content, body.expected_version)
    return PipelineSourceResponse(
        pipeline=name,
        file=_relative(path, store.root),
        workspace_file=_relative(path, svc.workspace_path),
        content=body.content,
        version=version,
    )


@router.post(
    "/{project_id}/validate",
    response_model=ValidateResponse,
    summary="Validate the project, with unsaved edits, without writing",
    description=(
        "The format-2 loader in every environment, then each node's `run:` against its "
        "function's signature (read from the syntax tree; nothing is imported). Every "
        "problem carries its file, line, node and, when there is one, a fix."
    ),
    dependencies=[Depends(require_permission("project.read"))],
)
async def validate_project_draft(
    project_id: str, body: ValidateRequest, svc: ProjectServiceDep
) -> ValidateResponse:
    from ducta.project_store.draft_validation import validate_draft

    # Not get_project(): that loads the configuration, and a project whose
    # configuration is broken is exactly the one that needs validating.
    with http_error_on(400):
        problems = await asyncio.to_thread(validate_draft, svc.store(project_id), body.files)
    models = [ProblemModel.from_problem(p) for p in problems]
    return ValidateResponse(ok=not any(m.severity == "error" for m in models), problems=models)


# ── Freshness: what changed since the last good run ──────


class NodeFreshnessModel(BaseModel):
    node: str
    pipeline: Optional[str] = None
    state: str = Field(description="fresh | stale | never")
    reasons: List[str] = Field(default_factory=list)
    last_run_id: Optional[str] = None
    last_run_at: Optional[str] = None


@router.get(
    "/{project_id}/staleness",
    response_model=List[NodeFreshnessModel],
    summary="Which nodes changed since their last successful run",
    description=(
        "Per node, in `env`: stale when its function changed since its pipeline's last "
        "successful run, or when it reads from a stale node; never when no successful run "
        "included it. Computed from the source and the run certificates; nothing is imported."
    ),
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_staleness(
    project_id: str, svc: ProjectServiceDep, manager: WorkspaceManagerDep, env: str = "dev"
) -> List[NodeFreshnessModel]:
    from ducta.project_store.staleness import freshness_dicts, node_freshness
    from ducta.runs.certificates import latest_successful

    with http_error_on(400):
        validate_environment_name(env)
    store = svc.store(project_id)

    def compute() -> List[Dict[str, Any]]:
        last_ok = latest_successful(manager.for_project(project_id).root, env)
        return freshness_dicts(node_freshness(store, last_ok))

    return [NodeFreshnessModel(**d) for d in await asyncio.to_thread(compute)]


# ── A node's settings, per environment, with their origin ─


class EffectiveConfigRow(BaseModel):
    key: str
    values: Dict[str, Any]
    sources: Dict[str, str] = Field(
        description="node | pipeline defaults | project defaults | framework default"
    )
    overridden: Dict[str, bool] = Field(description="Per environment: differs from base")


class EffectiveConfigResponse(BaseModel):
    environments: List[str]
    rows: List[EffectiveConfigRow]


@router.get(
    "/{project_id}/pipelines/{name}/nodes/{node}/effective-config",
    response_model=EffectiveConfigResponse,
    summary="A node's settings as they apply in each environment, and where each comes from",
    dependencies=[Depends(require_permission("pipeline.read"))],
)
async def get_node_effective_config(
    project_id: str, name: str, node: str, svc: ProjectServiceDep
) -> EffectiveConfigResponse:
    from ducta.project_store.errors import NodeNotFoundError as _NodeNotFound
    from ducta.setting.node_effective_config import effective_node_config

    store = svc.store(project_id)
    try:
        result = await asyncio.to_thread(effective_node_config, store.root, name, node)
    except KeyError as e:
        raise _NodeNotFound(str(e), detail={"node": node}) from e
    return EffectiveConfigResponse.model_validate(result)


# ── Dataset preview ──────────────────────────────────────


class DatasetColumn(BaseModel):
    name: str
    type: str


class DatasetPreviewResponse(BaseModel):
    dataset: str
    env: str
    available: bool
    reason: Optional[str] = Field(
        default=None, description="Why there is no preview, when there is none"
    )
    path: Optional[str] = None
    format: Optional[str] = None
    columns: List[DatasetColumn] = Field(default_factory=list)
    rows: List[Dict[str, Any]] = Field(default_factory=list)
    total_rows: Optional[int] = None
    modified_at: Optional[str] = Field(
        default=None, description="When the data was last written (local files only)"
    )


@router.get(
    "/{project_id}/datasets/{dataset}/preview",
    response_model=DatasetPreviewResponse,
    summary="The first rows and the columns of a dataset, as materialized in an environment",
    dependencies=[Depends(require_permission("execution.read"))],
)
async def preview_dataset(
    project_id: str,
    dataset: str,
    manager: WorkspaceManagerDep,
    current_user: CurrentUserDep,
    env: str = "dev",
    limit: int = Query(default=100, ge=1, le=1000),
    scratch: bool = Query(default=False, description="Read what the last sample run wrote"),
) -> DatasetPreviewResponse:
    from ducta.runs.dataset_preview import PreviewUnavailable, dataset_location, preview
    from ducta_server.services.data_access import check_can_read_rows, hidden_columns, mask_rows

    with http_error_on(400):
        validate_environment_name(env)
    project_dir = manager.for_project(project_id).root
    check_can_read_rows(current_user, env, project_dir)

    def read() -> Dict[str, Any]:
        path, fmt = dataset_location(project_dir, env, dataset, scratch=scratch)
        data = preview(path, fmt, limit)
        data["rows"] = mask_rows(
            data.get("rows") or [], hidden_columns(current_user, project_dir, env, dataset)
        )
        return data

    try:
        data = await asyncio.to_thread(read)
    except KeyError as e:
        raise HTTPException(
            status_code=404, detail=f"No dataset '{dataset}' in this project"
        ) from e
    except PreviewUnavailable as e:
        return DatasetPreviewResponse(dataset=dataset, env=env, available=False, reason=str(e))
    return DatasetPreviewResponse(dataset=dataset, env=env, available=True, **data)


# ── Lint configuration for the editor ────────────────────


@router.get(
    "/{project_id}/ruff-config",
    summary="The project's Ruff settings, for linting and formatting in the editor",
    description="`[tool.ruff]` from pyproject.toml, or ruff.toml / .ruff.toml, as JSON; {} if none.",
    dependencies=[Depends(require_permission("project.read"))],
)
async def get_ruff_config(project_id: str, svc: ProjectServiceDep) -> Dict[str, Any]:
    import tomllib

    root = svc.store(project_id).root
    for candidate in (root / "ruff.toml", root / ".ruff.toml"):
        if candidate.is_file():
            with http_error_on(400):
                return tomllib.loads(candidate.read_text(encoding="utf-8"))
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        with http_error_on(400):
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        ruff = (data.get("tool") or {}).get("ruff")
        return ruff if isinstance(ruff, dict) else {}
    return {}


# ── The last successful run of a pipeline ────────────────


class LastSuccessResponse(BaseModel):
    pipeline: str
    env: str
    run_id: Optional[str] = None
    started_at: Optional[str] = None
    git_commit: Optional[str] = Field(
        default=None, description="The commit the run's code was at, when it ran inside git"
    )
    git_dirty: Optional[bool] = Field(default=None, description="It ran uncommitted changes")


@router.get(
    "/{project_id}/pipelines/{name}/last-success",
    response_model=LastSuccessResponse,
    summary="A pipeline's last successful run in an environment, and the commit it ran",
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_last_success(
    project_id: str, name: str, manager: WorkspaceManagerDep, env: str = "dev"
) -> LastSuccessResponse:
    from ducta.runs.certificates import latest_successful

    with http_error_on(400):
        validate_environment_name(env)
    found = await asyncio.to_thread(latest_successful, manager.for_project(project_id).root, env)
    cert = found.get(name)
    if cert is None:
        return LastSuccessResponse(pipeline=name, env=env)
    environment = cert.get("environment") or {}
    return LastSuccessResponse(
        pipeline=name,
        env=env,
        run_id=cert.get("run_id"),
        started_at=cert.get("started_at"),
        git_commit=environment.get("git_commit"),
        git_dirty=environment.get("git_dirty"),
    )


# ── Metrics and freshness ────────────────────────────────


@router.get(
    "/{project_id}/metrics",
    summary="Runs, success rate, durations and SLA freshness, per pipeline and node",
    description=(
        "Read from the run certificates of `env` over the last `days` days: per pipeline its "
        "runs, success rate, p50/p95 duration, recent trend and whether its last success meets "
        "`metadata.sla`; per node its durations and failures."
    ),
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_project_metrics(
    project_id: str,
    svc: ProjectServiceDep,
    manager: WorkspaceManagerDep,
    env: str = "dev",
    days: int = Query(default=30, ge=1, le=365),
) -> Dict[str, Any]:
    from ducta.runs.certificates import certificates
    from ducta.runs.metrics import project_metrics

    with http_error_on(400):
        validate_environment_name(env)
    store = svc.store(project_id)

    def compute() -> Dict[str, Any]:
        slas: Dict[str, Optional[str]] = {}
        try:
            for name, pipeline in store.project().pipelines.items():
                sla = (pipeline.metadata or {}).get("sla")
                slas[name] = str(sla) if sla else None
        except Exception:  # noqa: BLE001 — a project that does not load still has its history
            pass
        root = manager.for_project(project_id).root
        certs = [data for _env, data in certificates(root, env)]
        return project_metrics(certs, slas, days=days)

    return await asyncio.to_thread(compute)


# ── Where things are written ─────────────────────────────


def _split_location(loc: str) -> Dict[str, Any]:
    file, _, line = loc.rpartition(":")
    return {"file": file, "line": int(line)} if line.isdigit() else {"file": loc, "line": None}


@router.get(
    "/{project_id}/locations",
    summary="Where each dataset, pipeline and node is written (file:line)",
    description="For go-to-definition in the editor: a dataset to its catalog entry, a node to "
    "its block in the pipeline file. Read without loading the project's code.",
    dependencies=[Depends(require_permission("project.read"))],
)
async def get_locations(project_id: str, svc: ProjectServiceDep) -> Dict[str, Any]:
    from ducta.setting.project.loader import read_project

    root = svc.store(project_id).root

    def read() -> Dict[str, Any]:
        located = read_project(root, expand=False)
        datasets: Dict[str, Any] = {}
        nodes: Dict[str, Any] = {}
        pipelines: Dict[str, Any] = {}
        for key, loc in located.where.items():
            if len(key) == 2 and key[0] == "catalog":
                datasets[key[1]] = _split_location(loc)
            elif len(key) == 4 and key[0] == "pipelines" and key[2] == "nodes":
                nodes[key[3]] = {**_split_location(loc), "pipeline": key[1]}
        for name, path in located.pipeline_files.items():
            pipelines[name] = {"file": path.relative_to(root).as_posix(), "line": 1}
        return {"datasets": datasets, "nodes": nodes, "pipelines": pipelines}

    with http_error_on(400, Exception):
        return await asyncio.to_thread(read)


# ── Governance ───────────────────────────────────────────


@router.get(
    "/{project_id}/governance",
    summary="Protected environments, and whether the current user may run in them",
    dependencies=[Depends(require_permission("project.read"))],
)
async def get_governance(
    project_id: str, svc: ProjectServiceDep, current_user: CurrentUserDep
) -> Dict[str, Any]:
    from ducta.project_store.governance import PROTECTED_PERMISSION, protected_environments

    protected = await asyncio.to_thread(protected_environments, svc.store(project_id).root)
    return {
        "protected_environments": protected,
        "can_run_protected": current_user.has_permission(PROTECTED_PERMISSION),
        "permission": PROTECTED_PERMISSION,
    }


# ── Debugger ─────────────────────────────────────────────


def _check_debug_allowed() -> None:
    from ducta_server.services import debugger

    if get_settings().auth_enabled and not get_settings().debug:
        # A shared server: a debugger can read and change anything in the process.
        raise HTTPException(
            status_code=403,
            detail="Debug runs are for a local server (auth off, or DEBUG=true)",
        )
    if not debugger.available():
        raise HTTPException(
            status_code=409,
            detail="debugpy is not installed where the API runs: pip install debugpy",
        )


@router.get(
    "/{project_id}/debugger",
    summary="Whether a run can be debugged, and how to attach an IDE",
    dependencies=[Depends(require_permission("pipeline.execute"))],
)
async def get_debugger(project_id: str, manager: WorkspaceManagerDep) -> Dict[str, Any]:
    from ducta_server.services import debugger

    root = manager.for_project(project_id).root
    port = debugger.DEFAULT_PORT  # each debug run has its own; this is the IDE example's
    allowed = not (get_settings().auth_enabled and not get_settings().debug)
    return {
        "available": debugger.available() and allowed,
        "reason": None
        if debugger.available() and allowed
        else ("Debug runs are for a local server" if not allowed else "pip install debugpy"),
        "host": debugger.HOST,
        "port": port,
        "root": str(root.resolve()),
        "vscode": debugger.attach_config(root, port),
    }


# ── Canvas edits ──────────────────────────────────────────


class PipelineOpsRequest(BaseModel):
    ops: List[Dict[str, Any]] = Field(
        min_length=1,
        max_length=200,
        description="connect | disconnect | add_output | remove_output | add_node | "
        "remove_node | set — applied in order, all or none",
    )
    expected_version: Optional[str] = Field(
        default=None, description="The pipelines' version this edit was made against (OCC)"
    )
    new_datasets: Dict[str, Dict[str, Any]] = Field(
        default_factory=dict,
        description="Datasets the edit introduces: name → catalog entry. Added to the catalog "
        "file their layer belongs in; existing names are left alone.",
    )


class PipelineOpsResponse(BaseModel):
    version: str = Field(description="The pipelines' new version — the next expected_version")
    inverse: List[Dict[str, Any]] = Field(description="Operations that undo this edit, in order")


@router.post(
    "/{project_id}/pipelines/{name}/ops",
    response_model=PipelineOpsResponse,
    summary="Edit a pipeline the way the canvas does",
    description=(
        "Small edits to the pipeline's file — connect a dataset to a node, add or remove a "
        "node, set one of its keys — applied to the YAML in place (comments and order kept), "
        "validated with the whole project, not committed. The response carries the inverse "
        "operations, which undo it."
    ),
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def apply_pipeline_ops(
    project_id: str, name: str, body: PipelineOpsRequest, svc: ProjectServiceDep
) -> PipelineOpsResponse:
    store = svc.store(project_id)
    version, inverse = await asyncio.to_thread(
        store.apply_pipeline_ops, name, body.ops, body.expected_version, body.new_datasets
    )
    return PipelineOpsResponse(version=version, inverse=inverse)


# ── Environments, side by side ───────────────────────────


class EnvironmentRow(BaseModel):
    key: str = Field(description="Dotted path, e.g. settings.max_parallel_nodes")
    values: Dict[str, Any] = Field(description="Effective value per environment ('base' first)")
    differs: bool = Field(description="Some environment changes it")
    overridden: Dict[str, bool] = Field(description="Per environment: differs from base")


class EnvironmentsCompareResponse(BaseModel):
    environments: List[str]
    rows: List[EnvironmentRow]


@router.get(
    "/{project_id}/environments/compare",
    response_model=EnvironmentsCompareResponse,
    summary="Effective configuration per environment, side by side",
    description=(
        "Every `paths` and `settings` value in force in each environment, plus the catalog "
        "and pipeline values an environment changes."
    ),
    dependencies=[Depends(require_permission("project.read"))],
)
async def compare_project_environments(
    project_id: str, svc: ProjectServiceDep
) -> EnvironmentsCompareResponse:
    from ducta.setting.environment_compare import compare_environments

    svc.get_project(project_id)
    result = await asyncio.to_thread(compare_environments, svc.store(project_id).root)
    return EnvironmentsCompareResponse.model_validate(result)


# ── Code index ────────────────────────────────────────────


class CodeFunction(BaseModel):
    name: str
    line: int
    params: List[str] = Field(default_factory=list)
    docstring: Optional[str] = None


class CodeIndexNode(BaseModel):
    node: str
    pipeline: Optional[str] = None
    module: str
    function: str
    file: str = Field(description="Relative to the project root")
    workspace_file: str = Field(description="Relative to the workspace root (/workspace/files)")
    line: Optional[int] = Field(default=None, description="Line of `def function`; null if absent")
    exists: bool
    params: List[str] = Field(default_factory=list)
    inputs: Dict[str, str] = Field(default_factory=dict)


class CodeIndexResponse(BaseModel):
    nodes: List[CodeIndexNode]
    files: Dict[str, List[CodeFunction]] = Field(
        description="Top-level functions of every file a node runs, by project-relative path"
    )


@router.get(
    "/{project_id}/code-index",
    response_model=CodeIndexResponse,
    summary="Which function each node runs, and where",
    description=(
        "For every node that runs project code: its module, function, file and the line of "
        "its `def`; and every top-level function of those files. Read from the syntax tree — "
        "no project module is imported."
    ),
    dependencies=[Depends(require_permission("node.read"))],
)
async def get_code_index(project_id: str, svc: ProjectServiceDep) -> CodeIndexResponse:
    from ducta.project_store.code_index import build_code_index

    svc.get_project(project_id)
    index = await asyncio.to_thread(build_code_index, svc.store(project_id), svc.workspace_path)
    return CodeIndexResponse.model_validate(index)


# ── Execute pipeline ──────────────────────────────────────


def _prepare_run(
    project_id: str,
    name: str,
    node_name: Optional[str],
    svc: ProjectService,
    manager: WorkspaceManager,
) -> Path:
    """Checks shared by execute and sweep; returns the directory to run from."""
    spec = svc.get_pipeline(project_id, name)
    PreflightValidator(manager.root).validate_pipeline(name, spec)
    if node_name is not None and node_name not in pipeline_node_names(spec):
        raise NodeNotFoundError(f"Node '{node_name}' not found in pipeline '{name}'")
    return manager.for_project(project_id).root


@router.post(
    "/{project_id}/pipelines/{name}/execute",
    response_model=ExecutionResponse,
    status_code=202,
    dependencies=[Depends(require_permission("pipeline.execute"))],
)
async def execute_project_pipeline(
    project_id: str,
    name: str,
    body: ExecuteRequest,
    exec_manager: ExecutionManagerDep,
    manager: WorkspaceManagerDep,
    svc: ProjectServiceDep,
    current_user: CurrentUserDep,
) -> ExecutionResponse:
    exec_source = _prepare_run(project_id, name, body.node_name, svc, manager)

    # validate_only: return a synthetic completed record without running
    if body.validate_only:
        now = datetime.now(timezone.utc)
        return ExecutionResponse(
            id=str(uuid.uuid4()),
            pipeline_name=name,
            project_id=project_id,
            env=body.env,
            status=ExecutionStatus.SUCCESS,
            dry_run=False,
            started_at=now,
            finished_at=now,
            exit_code=0,
            duration_seconds=0.0,
        )

    from ducta_server.services.governance import check_can_run

    check_can_run(current_user, body.env, svc.store(project_id).root)
    if body.debug:
        _check_debug_allowed()
    node_names = await asyncio.to_thread(_scope_nodes, svc, manager, project_id, name, body)
    if body.sample_rows and body.node_name and not node_names:
        # A sample run of one node is that node alone, reading its inputs as
        # materialized — never a re-run of the pipelines upstream of it.
        node_names = [body.node_name]
    return exec_manager.execute(
        source_path=exec_source,
        pipeline_name=name,
        env=body.env,
        node_name=body.node_name,
        node_names=node_names,
        sample_rows=body.sample_rows,
        debug=body.debug,
        pause_after=body.pause_after,
        dry_run=body.dry_run,
        start_date=body.start_date,
        end_date=body.end_date,
        project_id=project_id,
        user_id=current_user.id,
        model_version=body.model_version,
        hyperparams=body.hyperparams,
        sanity_only=body.sanity_only,
        reuse_upstream=body.reuse_upstream,
        rerun_all=body.rerun_all,
    )


def _scope_nodes(
    svc: ProjectService, manager: Any, project_id: str, name: str, body: ExecuteRequest
) -> Optional[List[str]]:
    """The nodes a scoped run covers; None for the whole pipeline (or one `node_name`)."""
    from ducta_server.services.run_scope import resolve_scope

    if not body.scope and not body.nodes:
        return None
    store = svc.store(project_id)
    members = list((store.pipelines().get(name) or {}).get("nodes") or [])
    not_fresh = None
    if body.scope == "stale":
        from ducta.project_store.staleness import node_freshness
        from ducta.runs.certificates import latest_successful

        last_ok = latest_successful(manager.for_project(project_id).root, body.env)
        not_fresh = [n for n, f in node_freshness(store, last_ok).items() if f.state != "fresh"]
    with http_error_on(400):
        return resolve_scope(body.scope, body.nodes, members, store.nodes(), not_fresh)


@router.post(
    "/{project_id}/pipelines/{name}/sweep",
    response_model=SweepResponse,
    status_code=202,
    dependencies=[Depends(require_permission("pipeline.execute"))],
    summary="Launch a hyperparameter sweep (one execution per combination)",
)
async def sweep_project_pipeline(
    project_id: str,
    name: str,
    body: SweepRequest,
    exec_manager: ExecutionManagerDep,
    manager: WorkspaceManagerDep,
    svc: ProjectServiceDep,
    current_user: CurrentUserDep,
) -> SweepResponse:
    from ducta_server.services.governance import check_can_run

    check_can_run(current_user, body.env, svc.store(project_id).root)
    exec_source = _prepare_run(project_id, name, body.node_name, svc, manager)
    with http_error_on(422, ValueError, KeyError):
        return exec_manager.execute_sweep(
            source_path=exec_source,
            pipeline_name=name,
            env=body.env,
            sweep=body.sweep,
            node_name=body.node_name,
            start_date=body.start_date,
            end_date=body.end_date,
            model_version=body.model_version,
            base_hyperparams=body.base_hyperparams,
            project_id=project_id,
            user_id=current_user.id,
        )


# ═══════════════════════════════════════════════════════════
# NODE SCHEMA (Enriched node information with connectivity)
# ═══════════════════════════════════════════════════════════


@router.get(
    "/{project_id}/pipelines/{pipeline_name}/nodes/schema",
    response_model=PipelineNodesSchemaResponse,
    dependencies=[Depends(require_permission("node.read"))],
    summary="Get the enriched schema of every node in a pipeline",
)
def get_pipeline_node_schemas(
    project_id: str,
    pipeline_name: str,
    svc: ProjectServiceDep,
    node_svc: NodeServiceDep,
    exec_manager: ExecutionManagerDep,
    dataset_svc: DatasetServiceDep,
    env: Optional[str] = None,
) -> PipelineNodesSchemaResponse:
    """
    Same detail as the per-node schema endpoint, for all of a pipeline's nodes in
    one request, plus the pipeline's latest run.

    With *env*, each node's last run also comes from that environment's run
    certificates, so a run started from the CLI counts too.

    A plain ``def`` on purpose: it reads the pipelines file, the node specs and
    each node's source file, so FastAPI runs it in the threadpool instead of on
    the event loop.
    """
    if env:
        with http_error_on(400):
            validate_environment_name(env)
    return NodeSchemaService(svc, node_svc, exec_manager, dataset_svc).build_all(
        project_id, pipeline_name, env
    )


@router.get(
    "/{project_id}/pipelines/{pipeline_name}/nodes/{node_id}/schema",
    response_model=PipelineNodeSchemaResponse,
    dependencies=[Depends(require_permission("node.read"))],
    summary="Get enriched node schema with I/O and execution info",
)
async def get_node_schema_in_pipeline(
    project_id: str,
    pipeline_name: str,
    node_id: str,
    svc: ProjectServiceDep,
    node_svc: NodeServiceDep,
    exec_manager: ExecutionManagerDep,
    dataset_svc: DatasetServiceDep,
) -> PipelineNodeSchemaResponse:
    """
    Get enriched schema information for a node within a pipeline context.

    Includes:
    - Node metadata (type, module, function, description)
    - Input/output datasets, resolved against ``input_config`` / ``output_config``
      so each carries its real format, filepath, write mode and schema
    - File path, size, existence
    - Quality checks and gate behavior
    - Last execution status, time, and duration
    """
    return NodeSchemaService(svc, node_svc, exec_manager, dataset_svc).build(
        project_id, pipeline_name, node_id
    )


# ── Sub-routers: the same /projects prefix and tag, kept in their own modules ──
from ducta_server.routes import (  # noqa: E402 — they import nothing from this module
    project_alerts,
    project_comments,
    project_plans,
    project_quality,
    project_templates,
    project_tests,
)

for _module in (
    project_templates,
    project_tests,
    project_quality,
    project_comments,
    project_alerts,
    project_plans,
):
    router.include_router(_module.router)
