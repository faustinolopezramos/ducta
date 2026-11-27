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

Quality of a node: its checks, column lineage, trying checks and failing rows.
Served under ``/projects`` by ``ducta_server.routes.projects``, which includes this router.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Dict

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

# ── Quality: a node's checks, tried on its data ──────────


@router.get(
    "/{project_id}/pipelines/{pipeline_name}/nodes/{node_name}/quality",
    summary="A node's quality block as written, and the datasets it writes",
    dependencies=[Depends(require_permission("node.read"))],
)
async def get_node_quality(
    project_id: str, pipeline_name: str, node_name: str, svc: ProjectServiceDep
) -> Dict[str, Any]:
    from ducta.setting.project.loader import read_project

    root = svc.store(project_id).root

    def read() -> Dict[str, Any]:
        located = read_project(root, expand=False)
        node = ((located.pipelines.get(pipeline_name) or {}).get("nodes") or {}).get(node_name)
        if not isinstance(node, dict):
            raise HTTPException(
                status_code=404, detail=f"Node '{node_name}' is not written in '{pipeline_name}'"
            )
        outputs = node.get("outputs") or []
        return {
            "quality": node.get("quality"),
            "outputs": list(outputs) if isinstance(outputs, list) else [],
            "uses_template": node.get("use"),
            "kind": node.get("kind", "transform"),
            "ingest": node.get("ingest"),
        }

    return await asyncio.to_thread(read)


_SQL_DIALECTS = {
    "sqlserver": "tsql",
    "postgresql": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "oracle": "oracle",
    "snowflake": "snowflake",
}


@router.get(
    "/{project_id}/pipelines/{pipeline_name}/nodes/{node_name}/column-lineage",
    summary="Which source columns each column an ingest node writes comes from",
    description="From the node's query (parsed with sqlglot, in its connection's dialect) or "
    "its table and columns. Python transforms are not analysed.",
    dependencies=[Depends(require_permission("node.read"))],
)
async def get_column_lineage(
    project_id: str, pipeline_name: str, node_name: str, svc: ProjectServiceDep
) -> Dict[str, Any]:
    from ducta.setting.connections import IngestionService
    from ducta.setting.project.loader import read_project
    from ducta_server.services.column_lineage import ingest_column_lineage

    root = svc.store(project_id).root

    def run() -> Dict[str, Any]:
        located = read_project(root, expand=False)
        node = ((located.pipelines.get(pipeline_name) or {}).get("nodes") or {}).get(node_name)
        if not isinstance(node, dict) or not isinstance(node.get("ingest"), dict):
            return {"columns": [], "note": "Only ingest nodes (SQL) have column lineage here"}
        ingest = node["ingest"]
        dialect = None
        try:
            kind = IngestionService(root).get_connection(str(ingest.get("source"))).get("type")
            dialect = _SQL_DIALECTS.get(str(kind or "").lower())
        except Exception:  # noqa: BLE001 — unknown connection: generic SQL
            pass
        return {**ingest_column_lineage(ingest, dialect), "dialect": dialect}

    return await asyncio.to_thread(run)


class TryChecksRequest(BaseModel):
    dataset: str
    env: str = "dev"
    checks: Dict[str, Any] = Field(description="check name → its parameters, as in a quality block")
    rows: int = Field(default=10_000, ge=1, le=1_000_000)


@router.post(
    "/{project_id}/quality/try",
    summary="Try quality checks on a dataset's data, without saving them or a report",
    description=(
        "Reads up to `rows` rows of `dataset` as materialized in `env` and runs `checks` on "
        "them: what a draft of a quality block would say about the data there now."
    ),
    dependencies=[Depends(require_permission("quality.run"))],
)
async def try_quality_checks(
    project_id: str, body: TryChecksRequest, svc: ProjectServiceDep, current_user: CurrentUserDep
) -> Dict[str, Any]:
    from ducta.runs.dataset_preview import PreviewUnavailable, dataset_location, read_frame
    from ducta_server.services.data_access import (
        check_can_read_rows,
        hidden_columns,
        names_in,
        refuse_hidden,
    )

    with http_error_on(400):
        validate_environment_name(body.env)
    root = svc.store(project_id).root
    check_can_read_rows(current_user, body.env, root)
    refuse_hidden(names_in(body.checks), hidden_columns(current_user, root, body.env, body.dataset))

    def run() -> Dict[str, Any]:
        import tempfile

        from ducta.check import ValidationPhaseRunner

        try:
            path, fmt = dataset_location(root, body.env, body.dataset)
            df, _cols, total = read_frame(path, fmt, body.rows)
        except KeyError as e:
            raise HTTPException(status_code=404, detail=f"No dataset '{body.dataset}'") from e
        except PreviewUnavailable as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        # A scratch workspace: trying checks must not leave reports behind.
        from ducta.check.core import QualityChecksFailed

        with tempfile.TemporaryDirectory(prefix="ducta-try-") as tmp:
            runner = ValidationPhaseRunner(workspace_path=tmp, fail_fast=False)
            try:
                report = runner.run(
                    dataset_name=body.dataset, df=df, config={"checks": body.checks}
                )
                results = report.to_dict().get("results") or []
            except QualityChecksFailed as failed:  # failing checks are the answer, not an error
                results = failed.to_dict()["results"]
        for r in results:
            # Trying runs on pandas; a check that needs Spark (SQL rules) was not
            # tried — reporting it as failed would blame the data for the engine.
            errors = ((r.get("details") or {}).get("rule_errors") or {}).values()
            if errors and all("only supported for spark" in str(e).lower() for e in errors):
                params = body.checks.get(r.get("check_name"), {}) or {}
                try:
                    from ducta_server.services.failing_rows import failing_mask

                    failing = int(failing_mask(df, "business_rules", params).sum())
                except Exception:  # noqa: BLE001 — a rule not interpreted here (sql_rules)
                    r["passed"] = None
                    r["not_tried"] = True
                    r["message"] = (
                        "Not tried here: these SQL rules run on Spark, in a real or sample run"
                    )
                    continue
                allowed = int(params.get("max_failures_allowed") or 0)
                r["passed"] = failing <= allowed
                r["message"] = (
                    f"{failing} row(s) break the rules"
                    + (f" (up to {allowed} allowed)" if allowed else "")
                    + " — evaluated here on the sampled rows"
                )
        return {
            "dataset": body.dataset,
            "env": body.env,
            "passed": all(r.get("passed") is not False for r in results),
            "results": results,
            "sampled_rows": len(df),
            "total_rows": total,
        }

    with http_error_on(422, ValueError):
        return await asyncio.to_thread(run)


class FailingRowsRequest(BaseModel):
    dataset: str
    env: str = "dev"
    check: str
    params: Dict[str, Any] = Field(default_factory=dict)
    rows: int = Field(default=100_000, ge=1, le=1_000_000, description="Rows to scan")
    limit: int = Field(default=50, ge=1, le=1000, description="Failing rows to return")


@router.post(
    "/{project_id}/quality/failing-rows",
    summary="The rows a quality check fails on",
    description="For checks whose verdict is about rows (null_rate, range, duplicates, "
    "prediction_contract, SQL business_rules): the failing rows of `dataset` as materialized "
    "in `env`, up to `limit`, and how many there are among the rows scanned.",
    dependencies=[Depends(require_permission("quality.read"))],
)
async def get_failing_rows(
    project_id: str, body: FailingRowsRequest, svc: ProjectServiceDep, current_user: CurrentUserDep
) -> Dict[str, Any]:
    from ducta.runs.dataset_preview import PreviewUnavailable, dataset_location, read_frame
    from ducta_server.services.data_access import (
        check_can_read_rows,
        hidden_columns,
        mask_rows,
        names_in,
        refuse_hidden,
    )
    from ducta_server.services.failing_rows import failing_rows

    with http_error_on(400):
        validate_environment_name(body.env)
    root = svc.store(project_id).root
    check_can_read_rows(current_user, body.env, root)
    hidden = hidden_columns(current_user, root, body.env, body.dataset)
    refuse_hidden(names_in(body.params), hidden)

    def run() -> Dict[str, Any]:
        try:
            path, fmt = dataset_location(root, body.env, body.dataset)
            df, _cols, _total = read_frame(path, fmt, body.rows)
        except KeyError as e:
            raise HTTPException(status_code=404, detail=f"No dataset '{body.dataset}'") from e
        except PreviewUnavailable as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        try:
            out = failing_rows(df, body.check, body.params, body.limit)
            out["rows"] = mask_rows(out["rows"], hidden)
            return out
        except (ValueError, KeyError) as e:
            raise HTTPException(status_code=422, detail=str(e)) from e

    return await asyncio.to_thread(run)
