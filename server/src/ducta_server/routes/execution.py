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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, cast

import msgpack  # type: ignore
from fastapi import (  # type: ignore
    APIRouter,
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.concurrency import run_in_threadpool
from loguru import logger  # type: ignore

from ducta_server.config import Settings, get_settings
from ducta_server.dependencies import (
    CurrentUserDep,
    ExecutionManagerDep,
    OptionalSourcePathDep,
    SourcePathDep,
    WebSocketAuthError,
    WorkspaceManagerDep,
    authenticate_websocket,
    extract_ws_token,
    require_permission,
    resolve_websocket_user,
)
from ducta_server.exceptions import ExecutionNotFoundError, http_error_on
from ducta_server.execution.manager import ExecutionManager
from ducta_server.models.execution import (
    BulkCancelRequest,
    BulkCancelResponse,
    ExecutionErrorDetail,
    ExecutionErrorsResponse,
    ExecutionListResponse,
    ExecutionResponse,
    LogEntry,
    QueueStatusResponse,
    StreamingRestartResponse,
    StreamingStatusResponse,
    StreamRowsResponse,
)

_WS_HEARTBEAT_INTERVAL = 30
_WS_TOKEN_REVALIDATION_INTERVAL = 60  # Reduced from 300s for better security
_WS_INACTIVITY_TIMEOUT = 600


def _get_exec_manager_ws(websocket: WebSocket) -> ExecutionManager:
    return cast(ExecutionManager, websocket.app.state.execution_manager)


router = APIRouter(prefix="/executions", tags=["Execution"])


@router.get(
    "/queue",
    response_model=QueueStatusResponse,
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_queue_status(exec_manager: ExecutionManagerDep) -> QueueStatusResponse:
    """Return current execution queue depth and concurrency stats."""
    stats = exec_manager.queue_status()
    return QueueStatusResponse(
        running=stats["active"],
        queued=stats["queued"],
        max_concurrent=stats["capacity"],
        total_queued=stats["total_queued"],
        total_completed=stats["total_completed"],
    )


@router.get(
    "",
    response_model=ExecutionListResponse,
    dependencies=[Depends(require_permission("execution.read"))],
)
async def list_executions(
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
    skip: int = 0,
    limit: int = 50,
    pipeline_name: Optional[str] = None,
    node_name: Optional[str] = None,
    status: Optional[str] = None,
    env: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    sweep_id: Optional[str] = None,
    project_id: Optional[str] = None,
    q: Optional[str] = None,
    workspace: OptionalSourcePathDep = None,
) -> ExecutionListResponse:
    user_id = current_user.id if current_user else None
    # Only this workspace's runs: the run store is shared, and project ids repeat
    # across workspaces (a copy of a project lists as the same project).
    executions, total = exec_manager.list_executions_paginated(
        skip=skip,
        limit=limit,
        user_id=user_id,
        pipeline_name=pipeline_name,
        node_name=node_name,
        status=status,
        env=env,
        since=since,
        until=until,
        sweep_id=sweep_id,
        project_id=project_id,
        q=q,
        workspace=workspace,
    )
    return ExecutionListResponse(
        executions=executions, count=len(executions), total=total, skip=skip, limit=limit
    )


@router.get(
    "/{execution_id}",
    response_model=ExecutionResponse,
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_execution(
    execution_id: str,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
) -> ExecutionResponse:
    user_id = current_user.id if current_user else None

    return await exec_manager.load_execution(execution_id, user_id=user_id)


async def _streaming_status_of(
    execution_id: str,
    exec_manager: ExecutionManager,
    current_user: Any,
    source_path: Optional[Path],
) -> Any:
    """The streams of an execution: from its engine, or from its journal once it has none."""
    from ducta_server.models.execution import ExecutionStatus
    from ducta_server.services.streaming_status import (
        journal_lookup,
        settle_interrupted,
        streaming_status,
    )

    user_id = current_user.id if current_user else None
    record = await exec_manager.load_execution(execution_id, user_id=user_id)  # 404 / ownership
    engine = exec_manager.get_active_engine(execution_id)

    def from_journal() -> List[Any]:
        # Without a source the project (so its journals) cannot be located.
        if not source_path:
            return []
        return journal_lookup(
            source_path,
            getattr(record, "project_id", None),
            str(getattr(record, "env", "")),
            str(getattr(record, "pipeline_name", "")),
            execution_id,
        )

    status = await run_in_threadpool(streaming_status, execution_id, engine, from_journal)
    raw = record.get("status") if isinstance(record, dict) else getattr(record, "status", None)
    finished = str(getattr(raw, "value", raw)) not in {
        ExecutionStatus.PENDING.value,
        ExecutionStatus.RUNNING.value,
        ExecutionStatus.PAUSED.value,
    }
    return record, settle_interrupted(status, finished)


@router.get(
    "/{execution_id}/streaming",
    response_model=StreamingStatusResponse,
    dependencies=[Depends(require_permission("execution.read"))],
    summary="The live state of an execution's streaming queries",
    description=(
        "For a streaming or hybrid execution that is still running: per pipeline, its "
        "queries' state, each node's latest batch throughput and the model it scores "
        "with. `active` is false once the execution holds no running engine; the "
        "stream is then read from its journal (`from_journal`, with `source`), "
        "`interrupted` when a server restart cut it off."
    ),
)
async def get_execution_streaming_status(
    execution_id: str,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
    source_path: OptionalSourcePathDep = None,
) -> StreamingStatusResponse:
    _, status = await _streaming_status_of(execution_id, exec_manager, current_user, source_path)
    return cast(StreamingStatusResponse, status)


@router.get(
    "/{execution_id}/streaming/nodes/{node}/rows",
    response_model=StreamRowsResponse,
    dependencies=[Depends(require_permission("execution.read"))],
    summary="The newest rows a streaming node has written",
    description=(
        "Reads the end of the node's sink (parquet, Delta, json or csv files in the "
        "project, newest file first, newest row first): the data the stream is landing "
        "right now. It reads files, not the query, so it works for a stopped run too. "
        "`available` is false, with a `reason`, for a sink with no files to read (kafka, "
        "console, memory, remote storage) or one that has written nothing yet."
    ),
)
async def get_streaming_node_rows(
    execution_id: str,
    node: str,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
    source_path: OptionalSourcePathDep = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> StreamRowsResponse:
    from ducta.runs.dataset_preview import PreviewUnavailable, sink_location, tail_rows
    from ducta_server.services.data_access import check_can_read_rows, hidden_columns, mask_rows
    from ducta_server.workspace.manager import WorkspaceManager

    record, status = await _streaming_status_of(
        execution_id, exec_manager, current_user, source_path
    )
    found = next(
        (n for p in status.pipelines for n in p.nodes if n.node == node),
        None,
    )
    if found is None:
        raise HTTPException(status_code=404, detail=f"No streaming node '{node}' in this execution")
    if not source_path or not getattr(record, "project_id", None):
        return StreamRowsResponse(
            node=node,
            available=False,
            reason="The project of this run is not known",
            sink=found.sink,
        )
    project_dir = WorkspaceManager(source_path).for_project(record.project_id).root
    env = str(getattr(record, "env", "") or "base")
    check_can_read_rows(current_user, env, project_dir)

    def read() -> Dict[str, Any]:
        fmt, path = sink_location(project_dir, env, found.sink or "")
        data = tail_rows(str(path), fmt, limit)
        # A sink named after a catalog dataset carries its metadata.pii.
        hidden = hidden_columns(current_user, project_dir, env, found.sink or "")
        data["rows"] = mask_rows(data.get("rows") or [], hidden)
        return data

    try:
        data = await asyncio.to_thread(read)
    except PreviewUnavailable as e:
        return StreamRowsResponse(node=node, available=False, reason=str(e), sink=found.sink)
    return StreamRowsResponse(
        node=node,
        available=True,
        sink=found.sink,
        format=data["format"],
        columns=data["columns"],
        rows=data["rows"],
        total_rows=data["total_rows"],
        newest_at=data["newest_at"],
    )


@router.post(
    "/{execution_id}/streaming/{stream_execution_id}/nodes/{node}/restart",
    response_model=StreamingRestartResponse,
    dependencies=[Depends(require_permission("execution.write"))],
    summary="Restart one node's streaming query",
    description=(
        "Stops the node's query and starts it again from its checkpoint, leaving the rest "
        "of the pipeline running. `stream_execution_id` is the pipeline id that "
        "`GET /executions/{id}/streaming` reports."
    ),
)
async def restart_execution_streaming_node(
    execution_id: str,
    stream_execution_id: str,
    node: str,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
) -> StreamingRestartResponse:
    user_id = current_user.id if current_user else None
    await exec_manager.load_execution(execution_id, user_id=user_id)  # 404 / ownership
    engine = exec_manager.get_active_engine(execution_id)
    if engine is None or not hasattr(engine, "restart_streaming_node"):
        raise HTTPException(status_code=409, detail="This execution holds no running stream")
    restarted = await run_in_threadpool(engine.restart_streaming_node, stream_execution_id, node)
    return StreamingRestartResponse(restarted=bool(restarted), node=node)


def note_protected_run_output(
    record: Any, source_path: Optional[Path] = None, root: Optional[Path] = None
) -> None:
    """Note, for the audit, that a protected environment's run output (logs, errors,
    diagnosis) was read. Not refused: whoever sees the run debugs it — a developer who
    cannot read its rows still needs to know why prod failed. *root* is the run's
    project; found from *source_path* when not given."""
    from ducta.project_store.governance import is_protected
    from ducta_server.services.data_access import DATA_READS, note_read

    if record is None or DATA_READS.get() is None:
        return  # nothing is recorded (auth off, or outside a request): skip the lookup
    if root is None and source_path is not None and getattr(record, "project_id", None):
        from ducta_server.workspace.manager import WorkspaceManager

        try:
            root = WorkspaceManager(source_path).for_project(record.project_id).root
        except Exception:  # noqa: BLE001 — unknown project: the default protected names apply
            root = None
    env = str(getattr(record, "env", "") or "base")
    if is_protected(env, root):
        note_read("protected_run_output", env=env, execution=getattr(record, "id", None))


async def _note_run_output_read(
    exec_manager: Any, execution_id: str, user_id: Optional[str], source_path: Optional[Path]
) -> None:
    """:func:`note_protected_run_output` for a route that has not loaded the run: loaded
    only when the audit records reads (auth on), so a poll of the logs costs nothing more."""
    from ducta_server.services.data_access import DATA_READS

    if DATA_READS.get() is None:
        return
    record = await exec_manager.load_execution(execution_id, user_id=user_id)
    note_protected_run_output(record, source_path)


@router.get(
    "/{execution_id}/logs",
    response_model=List[LogEntry],
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_execution_logs(
    execution_id: str,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
    since: Optional[str] = None,
    source_path: OptionalSourcePathDep = None,
) -> List[LogEntry]:
    """Get execution logs, optionally filtered since a timestamp (ISO format)."""
    user_id = current_user.id if current_user else None
    await _note_run_output_read(exec_manager, execution_id, user_id, source_path)
    # ExecutionNotFoundError from load_logs propagates to the global StoreError handler.
    all_logs = await exec_manager.load_logs(execution_id, user_id=user_id)

    if since:
        try:
            since_dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
            if since_dt.tzinfo is None:
                since_dt = since_dt.replace(tzinfo=timezone.utc)
            all_logs = [log for log in all_logs if log.timestamp and log.timestamp >= since_dt]
        except (ValueError, AttributeError, TypeError):
            logger.warning(f"Invalid 'since' timestamp: {since}, returning all logs")

    return all_logs


@router.get(
    "/{execution_id}/diagnosis",
    summary="Why a run failed: what kind of failure, where, and what changed since the last good run",
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_execution_diagnosis(
    execution_id: str,
    exec_manager: ExecutionManagerDep,
    manager: WorkspaceManagerDep,
    current_user: CurrentUserDep,
) -> dict:
    user_id = current_user.id if current_user else None
    # Memory first, then the persisted run: a diagnosis must survive a restart.
    record = await exec_manager.load_execution(execution_id, user_id=user_id)
    root = manager.for_project(record.project_id).root if record.project_id else None
    note_protected_run_output(record, root=root)
    return await run_in_threadpool(build_diagnosis, record, exec_manager, root)


def run_errors(execution_id: str) -> List[Dict[str, Any]]:
    """A run's errors, as recorded in its error log."""
    from ducta_server.execution.error_recovery import load_error_log_summary

    summary = load_error_log_summary(execution_id) or {}
    errors = []
    for entry in summary.get("errors", []):
        error = entry.get("error") or {}
        errors.append(
            {
                "node_id": entry.get("node_id"),
                "error_type": error.get("type"),
                "message": error.get("message"),
                "traceback": error.get("traceback"),
                "hint": entry.get("hint"),
            }
        )
    return errors


def build_diagnosis(record: Any, exec_manager: Any, project_root: Optional[Path]) -> dict:
    """Why *record* (a loaded execution) failed — see :mod:`ducta.runs.diagnosis`."""
    from ducta.runs.certificates import latest_successful, load_run_certificate
    from ducta.runs.diagnosis import diagnose

    errors = run_errors(record.id)

    def _last_good_from_history(project_root):
        before = record.started_at
        candidates = [
            e
            for e in exec_manager.list_executions()
            if e.project_id == record.project_id
            and e.pipeline_name == record.pipeline_name
            and e.env == record.env
            and e.status.value == "success"
            and e.certificate_run_id
            and e.started_at is not None
            and (before is None or e.started_at < before)
        ]
        for e in sorted(candidates, key=lambda e: e.started_at, reverse=True):
            try:
                found = load_run_certificate(project_root, e.certificate_run_id, record.env)
            except Exception:  # noqa: BLE001 — an unreadable baseline is no baseline
                found = None
            if found is not None:
                return found
        return None

    certificate = None
    last_ok = None
    if project_root is not None:
        if record.certificate_run_id:
            certificate = load_run_certificate(project_root, record.certificate_run_id, record.env)
        ok = latest_successful(project_root, record.env).get(record.pipeline_name)
        # The last good run before this one, not this one (a later success is no baseline).
        if ok and (
            not certificate or (ok.get("started_at") or "") < (certificate.get("started_at") or "")
        ):
            last_ok = ok
        else:
            # The project's own copies can be gone (older storage layout);
            # the run history still names the last good run's certificate.
            last_ok = _last_good_from_history(project_root)
    return diagnose(record.model_dump(mode="json"), errors, project_root, certificate, last_ok)


@router.get(
    "/{execution_id}/errors",
    response_model=ExecutionErrorsResponse,
    dependencies=[Depends(require_permission("execution.read"))],
)
async def get_execution_errors(
    execution_id: str,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
    source_path: OptionalSourcePathDep = None,
) -> ExecutionErrorsResponse:
    """Return categorized failures (type, category, full traceback, hint)
    for a finished execution. Empty result when the run recorded no errors."""
    user_id = current_user.id if current_user else None
    await _note_run_output_read(exec_manager, execution_id, user_id, source_path)
    # ExecutionNotFoundError propagates to the global StoreError handler.
    summary = exec_manager.get_execution_errors(execution_id, user_id=user_id)
    if summary is None:
        return ExecutionErrorsResponse(
            execution_id=execution_id,
            error_count=0,
            warning_count=0,
            has_critical_errors=False,
        )
    errors: List[ExecutionErrorDetail] = []
    for entry in summary.get("errors", []):
        error = entry.get("error") or {}
        # Logs written before `hint` existed carry a `recovery_plan` whose
        # `notes` held the same guidance.
        hint = entry.get("hint") or (entry.get("recovery_plan") or {}).get("notes")
        errors.append(
            ExecutionErrorDetail(
                timestamp=entry.get("timestamp", ""),
                node_id=entry.get("node_id"),
                node_type=entry.get("node_type"),
                attempt=entry.get("attempt", 1),
                error_type=error.get("type", "Exception"),
                message=error.get("message", ""),
                category=error.get("category", "unknown"),
                traceback=error.get("traceback", ""),
                traceback_lines=error.get("traceback_lines", []),
                hint=hint,
            )
        )
    return ExecutionErrorsResponse(
        execution_id=execution_id,
        error_count=summary.get("error_count", len(errors)),
        warning_count=summary.get("warning_count", 0),
        has_critical_errors=summary.get("has_critical_errors", False),
        errors=errors,
        warnings=summary.get("warnings", []),
    )


@router.post(
    "/{execution_id}/cancel",
    response_model=ExecutionResponse,
    dependencies=[Depends(require_permission("execution.write"))],
)
async def cancel_execution(
    execution_id: str,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
) -> ExecutionResponse:
    user_id = current_user.id if current_user else None
    # ExecutionNotFoundError propagates to the global StoreError handler.
    exec_manager.cancel_execution(execution_id, user_id=user_id)
    return exec_manager.get_execution(execution_id, user_id=user_id)


@router.post(
    "/bulk-cancel",
    response_model=BulkCancelResponse,
    dependencies=[Depends(require_permission("execution.write"))],
)
async def bulk_cancel_executions(
    body: BulkCancelRequest,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
) -> BulkCancelResponse:
    """Cancel many executions at once. Non-cancellable/unknown IDs are skipped."""
    user_id = current_user.id if current_user else None
    cancelled: List[str] = []
    skipped: List[str] = []
    for execution_id in body.execution_ids:
        try:
            if exec_manager.cancel_execution(execution_id, user_id=user_id):
                cancelled.append(execution_id)
            else:
                skipped.append(execution_id)
        except ExecutionNotFoundError:
            skipped.append(execution_id)
    return BulkCancelResponse(cancelled=cancelled, skipped=skipped)


@router.post(
    "/{execution_id}/resume",
    summary="Resume a run paused at a data breakpoint",
    dependencies=[Depends(require_permission("execution.write"))],
)
async def resume_execution(
    execution_id: str,
    exec_manager: ExecutionManagerDep,
    current_user: CurrentUserDep,
) -> Dict[str, Any]:
    if not exec_manager.resume(execution_id):
        raise HTTPException(status_code=409, detail="The run is not paused at a breakpoint")
    return {"resumed": execution_id}


@router.post(
    "/{execution_id}/retry",
    response_model=ExecutionResponse,
    status_code=202,
    dependencies=[Depends(require_permission("execution.write"))],
)
async def retry_execution(
    execution_id: str,
    exec_manager: ExecutionManagerDep,
    source_path: SourcePathDep,
    current_user: CurrentUserDep,
) -> ExecutionResponse:
    """Clone a terminal execution and re-enqueue it with the same parameters."""
    user_id = current_user.id if current_user else None
    if current_user is not None:
        from ducta_server.services.governance import check_can_run
        from ducta_server.workspace.manager import WorkspaceManager

        original = exec_manager.get_execution(execution_id)
        root = None
        if original.project_id:
            try:
                root = WorkspaceManager(source_path).for_project(original.project_id).root
            except Exception:  # noqa: BLE001 — unknown project: the default protected names apply
                root = None
        check_can_run(current_user, original.env, root)
    # ExecutionNotFoundError propagates to the global StoreError handler.
    with http_error_on(400):
        return exec_manager.retry(execution_id, source_path=source_path, user_id=user_id)


_TERMINAL_STATUSES = frozenset({"success", "failed", "cancelled", "interrupted"})

ws_router = APIRouter(prefix="/ws", tags=["WebSocket"])


@ws_router.websocket("/logs/{execution_id}")
async def stream_logs_ws(
    websocket: WebSocket,
    execution_id: str,
    exec_manager: ExecutionManager = Depends(_get_exec_manager_ws),
    settings: Settings = Depends(get_settings),
) -> None:
    user = await authenticate_websocket(websocket, settings, permission="execution.read")
    if user is None:
        return

    token = extract_ws_token(websocket)

    await websocket.accept()
    logger.info("WebSocket connected for execution {id}", id=execution_id)

    token_validated_at = datetime.now(tz=timezone.utc)
    last_activity = datetime.now(tz=timezone.utc)

    async def heartbeat_and_validate():
        nonlocal token_validated_at, last_activity
        while True:
            try:
                await asyncio.sleep(_WS_HEARTBEAT_INTERVAL)
                now = datetime.now(tz=timezone.utc)
                if (now - last_activity).total_seconds() > _WS_INACTIVITY_TIMEOUT:
                    await websocket.close(code=1000, reason="Inactivity timeout")
                    return
                try:
                    await websocket.send_json({"type": "heartbeat", "timestamp": now.isoformat()})

                    last_activity = now
                except Exception as exc:  # noqa: BLE001 — logged: answered as an error, the server keeps serving
                    logger.debug(
                        "WebSocket heartbeat send failed (socket likely closed): {exc}", exc=exc
                    )
                    return

                if (now - token_validated_at).total_seconds() > _WS_TOKEN_REVALIDATION_INTERVAL:
                    try:
                        revalidated_user = await resolve_websocket_user(settings, token)
                        if settings.auth_enabled and not revalidated_user.has_permission(
                            "execution.read"
                        ):
                            await websocket.close(
                                code=1008, reason="Token invalid or permissions revoked"
                            )
                            return
                        token_validated_at = now
                    except WebSocketAuthError as e:
                        await websocket.close(code=e.code, reason=e.reason)
                        return
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001 — logged: answered as an error, the server keeps serving
                logger.debug("WebSocket heartbeat loop exiting unexpectedly: {exc}", exc=exc)
                return

    hb_task = asyncio.create_task(heartbeat_and_validate())

    use_msgpack = websocket.query_params.get("format") == "msgpack"

    try:
        async for batch in exec_manager.stream_logs(execution_id, user_id=user.id):
            try:
                last_activity = datetime.now(tz=timezone.utc)
                data = [entry.as_serialized_dict() for entry in batch]
                if use_msgpack:
                    await websocket.send_bytes(msgpack.packb(data, use_bin_type=True))
                else:
                    await websocket.send_json(data)
            except Exception:  # noqa: BLE001 — answered as an error, the server keeps serving
                break

        await websocket.close(code=1000, reason="Stream completed")

    except ExecutionNotFoundError as exc:
        try:
            await websocket.close(code=1008, reason=f"Execution not found: {exc.message}")
        except Exception:  # noqa: BLE001 — ignored: answered as an error, the server keeps serving
            pass
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001 — logged: answered as an error, the server keeps serving
        logger.exception("WebSocket error for execution {id}: {exc}", id=execution_id, exc=exc)
        try:
            await websocket.close(code=1011, reason="Internal server error")
        except Exception:  # noqa: BLE001 — ignored: answered as an error, the server keeps serving
            pass
    finally:
        hb_task.cancel()
        try:
            await hb_task
        except asyncio.CancelledError:
            pass
