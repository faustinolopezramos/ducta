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

Node and pipeline templates, and extracting new ones from a project.
Served under ``/projects`` by ``ducta_server.routes.projects``, which includes this router.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ducta_server.dependencies import (
    require_permission,
)

if TYPE_CHECKING:
    pass

from ducta_server.routes._project_deps import ProjectServiceDep

router = APIRouter()

# ── Node templates ───────────────────────────────────────


@router.get(
    "/{project_id}/templates/nodes",
    summary="The project's node templates (templates/nodes/*.yaml)",
    dependencies=[Depends(require_permission("project.read"))],
)
async def list_node_templates(project_id: str, svc: ProjectServiceDep) -> Dict[str, Any]:
    from ducta.setting.project.defaults import NODE_TEMPLATES_DIR, template_param_values
    from ducta.setting.project.files import load

    root = svc.store(project_id).root
    out: List[Dict[str, Any]] = []
    folder = root / NODE_TEMPLATES_DIR
    for path in sorted(folder.glob("*.y*ml")) if folder.is_dir() else []:
        try:
            doc = load(path)
        except Exception as e:  # noqa: BLE001 — a broken template is listed as broken
            out.append({"name": path.stem, "file": str(path.relative_to(root)), "error": str(e)})
            continue
        declared = (doc.get("params") or {}) if isinstance(doc, dict) else {}
        defaults = template_param_values(declared) if isinstance(declared, dict) else {}
        out.append(
            {
                "name": path.stem,
                "file": str(path.relative_to(root)),
                "description": doc.get("description") if isinstance(doc, dict) else None,
                "params": [
                    {
                        "name": k,
                        "required": v in (None, "<required>"),
                        "default": None if v in (None, "<required>") else v,
                    }
                    for k, v in defaults.items()
                ],
                "run": (doc.get("node") or {}).get("run") if isinstance(doc, dict) else None,
            }
        )
    return {"templates": out}


@router.get(
    "/{project_id}/templates/pipelines",
    summary="The project's subpipelines (templates/pipelines/*.yaml)",
    dependencies=[Depends(require_permission("project.read"))],
)
async def list_pipeline_templates(project_id: str, svc: ProjectServiceDep) -> Dict[str, Any]:
    from ducta.setting.project.defaults import PIPELINE_TEMPLATES_DIR, template_param_values
    from ducta.setting.project.files import load

    root = svc.store(project_id).root
    folder = root / PIPELINE_TEMPLATES_DIR
    out: List[Dict[str, Any]] = []
    for path in sorted(folder.glob("*.y*ml")) if folder.is_dir() else []:
        try:
            doc = load(path)
        except Exception as e:  # noqa: BLE001 — a broken subpipeline is listed as broken
            out.append({"name": path.stem, "file": str(path.relative_to(root)), "error": str(e)})
            continue
        declared = (doc.get("params") or {}) if isinstance(doc, dict) else {}
        defaults = template_param_values(declared) if isinstance(declared, dict) else {}
        out.append(
            {
                "name": path.stem,
                "file": str(path.relative_to(root)),
                "description": doc.get("description") if isinstance(doc, dict) else None,
                "nodes": list((doc.get("nodes") or {}).keys()) if isinstance(doc, dict) else [],
                "params": [
                    {
                        "name": k,
                        "required": v in (None, "<required>"),
                        "default": None if v in (None, "<required>") else v,
                    }
                    for k, v in defaults.items()
                ],
            }
        )
    return {"templates": out}


class ExtractSubpipelineRequest(BaseModel):
    template: str = Field(min_length=1, max_length=80)
    nodes: List[str] = Field(min_length=1)
    expected_sha: Optional[str] = None


@router.post(
    "/{project_id}/pipelines/{pipeline_name}/extract-subpipeline",
    summary="Move nodes into a subpipeline and use it in their place",
    description="Writes templates/pipelines/<template>.yaml with the nodes as they are and "
    "replaces them with one `use: pipeline:<template>` node. The expanded pipeline is the same "
    "(names and datasets kept). One validated transaction.",
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def extract_subpipeline(
    project_id: str, pipeline_name: str, body: ExtractSubpipelineRequest, svc: ProjectServiceDep
) -> Dict[str, Any]:
    store = svc.store(project_id)
    path = await asyncio.to_thread(
        store.extract_subpipeline, pipeline_name, body.nodes, body.template, body.expected_sha
    )
    return {"template": body.template, "file": str(path.relative_to(store.root))}


class ExtractTemplateRequest(BaseModel):
    template: str = Field(min_length=1, max_length=80)
    params: List[str] = Field(default_factory=list, description="Node keys that become parameters")
    expected_sha: Optional[str] = None


@router.post(
    "/{project_id}/pipelines/{pipeline_name}/nodes/{node_name}/extract-template",
    summary="Move a node's configuration into a reusable node template",
    description=(
        "Writes templates/nodes/<template>.yaml with the node's configuration and rewrites "
        "the node as `use: <template>` (its inputs, outputs and depends_on stay). Each key "
        "in `params` becomes a template parameter set by the node's `with`. One validated "
        "transaction: if the project would not load afterwards, nothing changes."
    ),
    dependencies=[Depends(require_permission("pipeline.write"))],
)
async def extract_node_template(
    project_id: str,
    pipeline_name: str,
    node_name: str,
    body: ExtractTemplateRequest,
    svc: ProjectServiceDep,
) -> Dict[str, Any]:
    store = svc.store(project_id)
    path = await asyncio.to_thread(
        store.extract_node_template,
        pipeline_name,
        node_name,
        body.template,
        body.params,
        body.expected_sha,
    )
    return {"template": body.template, "file": str(path.relative_to(store.root))}
