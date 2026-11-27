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

A project's alert rules: list, test and check them.
Served under ``/projects`` by ``ducta_server.routes.projects``, which includes this router.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ducta_server.dependencies import (
    WorkspaceManagerDep,
    require_permission,
)
from ducta_server.exceptions import http_error_on
from ducta_server.utils.validators import validate_environment_name

if TYPE_CHECKING:
    pass

from ducta_server.routes._project_deps import ProjectServiceDep

router = APIRouter()

# ── Alerts ───────────────────────────────────────────────


@router.get(
    "/{project_id}/alerts",
    summary="The project's alert rules (`alerts:` in ducta.yaml)",
    dependencies=[Depends(require_permission("project.read"))],
)
async def get_alert_rules(project_id: str, svc: ProjectServiceDep) -> Dict[str, Any]:
    import os

    rules = svc.store(project_id).project().project.alerts
    out = []
    for rule in rules:
        channels = []
        for c in rule.channels:
            var = c.webhook_env or c.url_env
            channels.append(
                {
                    **c.model_dump(),
                    # Whether the secret is there — never its value.
                    "configured": bool(os.environ.get(var))
                    if var
                    else bool(os.environ.get("DUCTA_SMTP_HOST")),
                }
            )
        out.append({"when": list(rule.when), "pipelines": rule.pipelines, "channels": channels})
    return {"rules": out}


class AlertTestRequest(BaseModel):
    rule: int = Field(ge=0, description="Index of the rule in `alerts:`")


@router.post(
    "/{project_id}/alerts/test",
    summary="Send a test message through one rule's channels",
    dependencies=[Depends(require_permission("project.write"))],
)
async def test_alert_rule(
    project_id: str, body: AlertTestRequest, svc: ProjectServiceDep
) -> Dict[str, Any]:
    from ducta.runs.alerts import AlertEvent, deliver

    rules = svc.store(project_id).project().project.alerts
    if body.rule >= len(rules):
        raise HTTPException(status_code=404, detail=f"There is no alert rule #{body.rule}")
    rule = rules[body.rule]
    event = AlertEvent(
        kind=rule.when[0],
        project=project_id,
        pipeline=rule.pipelines[0].replace("*", "example"),
        env="test",
        summary="This is a test alert from Ducta — nothing failed.",
    )
    return {"results": await asyncio.to_thread(deliver, event, [rule])}


@router.post(
    "/{project_id}/alerts/check",
    summary="Alert on pipelines late for their SLA (call it from a schedule)",
    description=(
        "For every pipeline with `metadata.sla` whose last success in `env` is too old, "
        "send the rules listening for `sla_miss`. Meant to be called periodically — a "
        "schedule, cron — since nothing else notices that a run did not happen."
    ),
    dependencies=[Depends(require_permission("pipeline.execute"))],
)
async def check_alerts(
    project_id: str, svc: ProjectServiceDep, manager: WorkspaceManagerDep, env: str = "prod"
) -> Dict[str, Any]:
    from ducta_server.services.alerts import check_sla

    with http_error_on(400):
        validate_environment_name(env)
    store = svc.store(project_id)
    return await asyncio.to_thread(check_sla, project_id, store, env)
