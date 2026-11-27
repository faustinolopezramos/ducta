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

Node snapshot tests: generate, list and run them.
Served under ``/projects`` by ``ducta_server.routes.projects``, which includes this router.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Dict, List, Optional, cast

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ducta_server.dependencies import (
    CurrentUserDep,
    require_permission,
)
from ducta_server.exceptions import http_error_on
from ducta_server.utils.validators import validate_environment_name

if TYPE_CHECKING:
    pass

from ducta_server.routes._project_deps import ProjectServiceDep

router = APIRouter()

# ── Tests from a run ─────────────────────────────────────


def _code_entry(svc: Any, project_id: str, node: str) -> Dict[str, Any]:
    from ducta.project_store.code_index import build_code_index

    index = build_code_index(svc.store(project_id), svc.workspace_path)
    entry = next((n for n in index["nodes"] if n["node"] == node), None)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Node '{node}' runs no project function")
    return cast(Dict[str, Any], entry)


class SnapshotTestRequest(BaseModel):
    env: str = "dev"
    rows: int = Field(default=20, ge=1, le=1000)
    overwrite: bool = False


@router.post(
    "/{project_id}/nodes/{node_name}/tests/snapshot",
    summary="Generate a snapshot test for a node from its materialized inputs",
    description=(
        "Writes the first `rows` rows of each input (as materialized in `env`) to "
        "tests/fixtures/<node>/ and tests/test_<node>_snapshot.py, which runs the node's "
        "function on them and pins the output's columns. Refuses to overwrite an existing "
        "test unless `overwrite`. The `metadata.pii` columns are written as stand-ins "
        "(listed in `masked`); a protected `env` takes `data.read.protected`."
    ),
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def generate_node_snapshot_test(
    project_id: str,
    node_name: str,
    body: SnapshotTestRequest,
    svc: ProjectServiceDep,
    current_user: CurrentUserDep,
) -> Dict[str, Any]:
    from ducta.runs.node_tests import generate_snapshot_test
    from ducta_server.services.data_access import check_can_read_rows

    with http_error_on(400):
        validate_environment_name(body.env)
    # Fixtures are rows copied into the workspace, where the file API serves them to
    # every role: a protected environment's rows take the permission its preview takes.
    # (Their metadata.pii columns are written as stand-ins, whoever asks.)
    check_can_read_rows(current_user, body.env, svc.store(project_id).root)

    def make() -> Dict[str, Any]:
        entry = _code_entry(svc, project_id, node_name)
        store = svc.store(project_id)
        outputs: List[str] = []
        for p in store.project().pipelines.values():
            if node_name in p.nodes:
                outputs = list(getattr(p.nodes[node_name], "outputs", None) or [])
        return generate_snapshot_test(
            project_root=store.root,
            env=body.env,
            node=node_name,
            module=entry["module"],
            function=entry["function"],
            source_file=store.root / entry["file"],
            inputs=entry.get("inputs") or {},
            output=outputs[0] if outputs else None,
            rows=body.rows,
            overwrite=body.overwrite,
        )

    try:
        return await asyncio.to_thread(make)
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=f"{e} exists — regenerate to replace it") from e
    except LookupError as e:
        raise HTTPException(
            status_code=409,
            detail=f"Not materialized: {e}. Run the pipeline in this environment first.",
        ) from e


@router.get(
    "/{project_id}/nodes/{node_name}/tests",
    summary="The test files that cover a node",
    dependencies=[Depends(require_permission("node.read"))],
)
async def list_node_tests(
    project_id: str, node_name: str, svc: ProjectServiceDep
) -> Dict[str, Any]:
    from ducta.runs.node_tests import tests_for

    entry = await asyncio.to_thread(_code_entry, svc, project_id, node_name)
    return {"files": tests_for(svc.store(project_id).root, node_name, entry["function"])}


class RunTestsRequest(BaseModel):
    node: Optional[str] = Field(default=None, description="Run the tests that cover this node")
    paths: List[str] = Field(default_factory=list, description="Or these test files / node ids")


@router.post(
    "/{project_id}/tests/run",
    summary="Run the project's tests (for one node, some files, or all) with pytest",
    description=(
        "Runs pytest in the project directory with the API's Python and returns each test's "
        "outcome with the file:line where it failed. Tests run project code: it needs "
        "`pipeline.execute`."
    ),
    dependencies=[Depends(require_permission("pipeline.execute"))],
)
async def run_project_tests(
    project_id: str, body: RunTestsRequest, svc: ProjectServiceDep
) -> Dict[str, Any]:
    from ducta.runs.node_tests import run_tests, tests_for

    root = svc.store(project_id).root
    targets = list(body.paths)
    if body.node:
        entry = await asyncio.to_thread(_code_entry, svc, project_id, body.node)
        targets += tests_for(root, body.node, entry["function"])
        if not targets:
            return {
                "ok": True,
                "tests": [],
                "summary": {},
                "output": "No tests cover this node yet.",
            }
    for t in targets:
        target = (root / t.split("::")[0]).resolve()
        if root.resolve() not in target.parents:
            raise HTTPException(status_code=400, detail=f"{t} is outside the project")
    from ducta_server.execution.child_runner import child_environment

    return await asyncio.to_thread(run_tests, root, targets, env=child_environment())
