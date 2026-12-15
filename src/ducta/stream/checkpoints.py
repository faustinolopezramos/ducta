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

import os
import re
import shutil
import threading
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set

from loguru import logger  # type: ignore

from ducta.gate.constants import is_cloud_path, join_path
from ducta.setting.environments import sanitize_env_for_path
from ducta.setting.interpolator import VariableInterpolator
from ducta.stream.context_utils import get_active_env, get_context_value
from ducta.stream.exceptions import StreamingConfigurationError, StreamingError


class CheckpointManager:
    """Resolves, sanitizes, and reserves streaming checkpoint locations.

    Extracted from StreamingQueryManager (composition, not inheritance) so
    checkpoint path logic can be tested and reasoned about in isolation.
    Reservation state (`_reserved_checkpoints`) is owned here, but the lock
    guarding it is shared with the caller's active-queries lock (passed in per
    call) — the original implementation used a single lock for both active
    queries and checkpoint reservations, and that must not change.
    """

    def __init__(self, context: Any):
        self.context = context
        self._reserved_checkpoints: Set[str] = set()

    @staticmethod
    def is_cloud_path(path: str) -> bool:
        """Check if path is on a cloud filesystem.

        Anything else goes through pathlib, which folds ``s3a://bucket`` into
        ``s3a:/bucket`` - a path no Hadoop filesystem resolves.
        """
        return is_cloud_path(str(path))

    @staticmethod
    def sanitize_path_component(component: str) -> str:
        """Sanitize a user-supplied path component to prevent directory traversal."""
        s = str(component)
        # Remove Unicode control (Cc) and format (Cf) characters, which include
        # bidirectional override codepoints that can spoof file paths in terminals.
        s = "".join(ch for ch in s if unicodedata.category(ch) not in ("Cc", "Cf"))
        # Replace path-separator characters and colons with underscores.
        sanitized = re.sub(r"[/\\:]+", "_", s).strip("_. ")
        return sanitized if sanitized else "_unnamed"

    def determine_checkpoint_base(self, base_checkpoint: Optional[str]) -> str:
        """Determine the base directory for checkpoints.

        *base_checkpoint* (a node's own `streaming.checkpoint`/
        `checkpoint_location`) is returned as-is — it already went through the
        general config interpolator before reaching here, so any
        ${output_path}/${environment} in it is already resolved. The two
        fallbacks below are read directly from the raw config and are not
        interpolated by anything upstream, so this method scopes them itself:
        same convention CoreSettings._resolve_scoped_dir applies to
        run_certificate_dir/chain_state_dir (${output_path}/${environment},
        and still env-scoped even when the value doesn't reference
        ${environment}) — without it, a project that leans on either fallback
        instead of setting checkpoint_location per node would collide every
        environment's streaming checkpoints in one directory.
        """
        if base_checkpoint:
            return base_checkpoint

        gs: Dict[str, Any] = {}
        checkpoints_base = None
        try:
            raw_gs = get_context_value(self.context, "global_config", {}) or {}
            if isinstance(raw_gs, dict):
                gs = raw_gs
                checkpoints_base = gs.get("checkpoints_base")
        except Exception as e:  # noqa: BLE001 — logged: a checkpoint probe that fails is treated conservatively
            logger.debug(f"Could not read global_config.checkpoints_base: {e}")
            checkpoints_base = None

        env = get_active_env(self.context)
        # context.output_path (a Context's promoted top-level attribute) is
        # preferred over global_config.output_path so ${output_path} in a
        # checkpoints_base template resolves the same value the naked
        # fallback below would use.
        output_path = get_context_value(self.context, "output_path", None) or gs.get("output_path")

        if checkpoints_base:
            return self._scope_by_environment(str(checkpoints_base), gs, output_path, env)

        if output_path is None:
            raise StreamingConfigurationError(
                "No checkpoint base directory is configured. "
                "Set one of: node 'streaming.checkpoint', "
                "global_config.checkpoints_base, or context.output_path. "
                "Falling back to a system temp directory is not allowed in production "
                "because checkpoints may be lost on OS restart.",
                config_section="streaming.checkpoint / global_config.checkpoints_base",
            )
        return join_path(str(output_path), sanitize_env_for_path(env), "streaming_checkpoints")

    @staticmethod
    def _scope_by_environment(
        template: str, gs: Dict[str, Any], output_path: Optional[str], env: Optional[str]
    ) -> str:
        """Interpolate ${output_path}/${environment} in *template*, env-scoping
        it even when it doesn't reference ${environment} itself — see
        determine_checkpoint_base's docstring."""
        safe_env = sanitize_env_for_path(env)
        has_env_placeholder = "${environment}" in template
        resolved = template
        if "${" in template:
            variables = {**gs, "output_path": output_path or ".", "environment": safe_env}
            resolved = VariableInterpolator.interpolate(template, variables)
        if not has_env_placeholder:
            resolved = join_path(resolved, safe_env)
        return resolved

    @staticmethod
    def build_checkpoint_path(checkpoint_base: str, pipeline_name: str, node_name: str) -> str:
        """Build the full checkpoint path from base and identifiers.

        Deliberately deterministic — pipeline + node only, no per-run id. Spark
        Structured Streaming's checkpoint is how a query resumes from where the
        last run left off; a path that changed on every invocation (this used to
        append a fresh `uuid4().hex` per run) meant no query ever actually
        resumed; every run silently reprocessed the source from scratch and,
        for an append-mode sink, duplicated every row the previous run already
        wrote. `validate_and_reserve` (below) already rejects two *concurrent*
        queries claiming the same path, which was the only real reason to make
        it unique — a fresh id per run was never required for that.
        """
        safe_pipeline = CheckpointManager.sanitize_path_component(pipeline_name)
        safe_node = CheckpointManager.sanitize_path_component(node_name)
        if CheckpointManager.is_cloud_path(checkpoint_base):
            return f"{checkpoint_base.rstrip('/')}/{safe_pipeline}/{safe_node}"
        # A local checkpoint_base may be given as a file:// URI (Spark accepts
        # those for checkpointLocation); strip the scheme before handing it to
        # pathlib, which would otherwise treat "file:" as a literal directory name.
        local_base = (
            checkpoint_base[len("file://") :]
            if checkpoint_base.startswith("file://")
            else checkpoint_base
        )
        return str(Path(local_base) / safe_pipeline / safe_node)

    def locate_checkpoint(
        self,
        base_checkpoint: Optional[str],
        pipeline_name: str,
        node_name: str,
        spark: Any = None,
    ) -> str:
        """The node's checkpoint: ``<base>/<pipeline>/<node>``, without creating it.

        The streaming phase of a ``type: hybrid`` pipeline used to run as
        ``<pipeline>__streaming``. A checkpoint left there (and none under the
        pipeline's name yet) is used where it is, so the stream resumes: a new one
        would restart its batch ids, and a parquet/json/csv sink skips the ids its
        ``_spark_metadata`` already lists, dropping the new rows without a word.
        """
        base = self.determine_checkpoint_base(base_checkpoint)
        current = self.build_checkpoint_path(base, pipeline_name, node_name)
        if not is_hybrid_pipeline(self.context, pipeline_name):
            return current
        old = self.build_checkpoint_path(base, pipeline_name + OLD_HYBRID_SUFFIX, node_name)
        if has_batches(current, spark) is False and has_batches(old, spark):
            return old
        return current

    def ensure_checkpoint_dir(self, checkpoint_path: str) -> None:
        """Ensure checkpoint directory exists for local filesystems."""
        try:
            Path(checkpoint_path).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise StreamingError(
                f"Cannot create checkpoint directory '{checkpoint_path}': {str(e)}",
                error_code="CHECKPOINT_CREATION_ERROR",
                context={"checkpoint_path": checkpoint_path},
                cause=e,
            ) from e

    def get_checkpoint_location(
        self,
        base_checkpoint: Optional[str],
        pipeline_name: str,
        node_name: str,
        spark: Any = None,
    ) -> str:
        """Get checkpoint location for the streaming query with validation."""
        try:
            checkpoint_path = self.locate_checkpoint(
                base_checkpoint, pipeline_name, node_name, spark
            )

            if not self.is_cloud_path(checkpoint_path):
                self.ensure_checkpoint_dir(checkpoint_path)

            return checkpoint_path

        except Exception as e:
            logger.error(f"Error setting up checkpoint location: {str(e)}")
            if isinstance(e, StreamingError):
                raise
            else:
                raise StreamingError(
                    f"Failed to setup checkpoint location: {str(e)}",
                    error_code="CHECKPOINT_SETUP_ERROR",
                    cause=e,
                ) from e

    def validate_and_reserve(
        self,
        checkpoint_path: str,
        node_name: str,
        active_queries: Dict[str, Dict[str, Any]],
        active_queries_lock: threading.Lock,
        is_active: Optional[Callable[[Any], bool]] = None,
    ) -> None:
        """Atomically validate and reserve a checkpoint path to prevent concurrent-start races.

        `active_queries`/`active_queries_lock` belong to the caller (query
        lifecycle tracking); this method only inspects them to detect
        collisions and reuses the same lock so reservation state and active
        queries stay consistent under one critical section, exactly as before
        this class existed.

        *is_active* tells a live query from one that already ended (it failed,
        or finished on its own under a terminating trigger). An ended query no
        longer owns its checkpoint: its entry is dropped here instead of
        blocking every later start — notably a restart of the very node that
        failed — with a misleading "already in use".
        """
        with active_queries_lock:
            if is_active is not None:
                for stale_key in [
                    key
                    for key, info in active_queries.items()
                    if info.get("resolved_checkpoint") == checkpoint_path
                    and not self._query_alive(info.get("query"), is_active)
                ]:
                    del active_queries[stale_key]
            for query_key, query_info in active_queries.items():
                existing_checkpoint = query_info.get("resolved_checkpoint")
                if existing_checkpoint and existing_checkpoint == checkpoint_path:
                    existing_node = query_info.get("node_name", "unknown")
                    raise StreamingConfigurationError(
                        f"Checkpoint location '{checkpoint_path}' is already in use by query '{existing_node}'. "
                        f"Each streaming query must have a unique checkpoint location.",
                        config_section="streaming.checkpoint_location",
                        config_value=checkpoint_path,
                        context={
                            "current_node": node_name,
                            "conflicting_node": existing_node,
                            "query_key": query_key,
                        },
                    )
            if checkpoint_path in self._reserved_checkpoints:
                raise StreamingConfigurationError(
                    f"Checkpoint location '{checkpoint_path}' is already reserved by another starting query. "
                    f"Each streaming query must have a unique checkpoint location.",
                    config_section="streaming.checkpoint_location",
                    config_value=checkpoint_path,
                    context={"current_node": node_name},
                )
            self._reserved_checkpoints.add(checkpoint_path)

    @staticmethod
    def _query_alive(query: Any, is_active: Callable[[Any], bool]) -> bool:
        """Whether *query* still runs; an unreadable state counts as alive (never
        free a checkpoint on a guess)."""
        if query is None:
            return False
        try:
            return bool(is_active(query))
        except Exception:  # noqa: BLE001 — falls back: a checkpoint probe that fails is treated conservatively
            return True

    def release_reservation(
        self, checkpoint_path: str, active_queries_lock: threading.Lock
    ) -> None:
        """Release a reserved checkpoint when Spark startup fails before query registration."""
        with active_queries_lock:
            self._reserved_checkpoints.discard(checkpoint_path)

    def discard_reservation(self, checkpoint_path: str) -> None:
        """Drop a reservation once ownership has transferred to an active query.

        Caller (StreamingQueryManager.create_and_start_query) must already hold
        the active-queries lock when calling this — it performs no locking of
        its own, matching the original inline `self._reserved_checkpoints.discard(...)`.
        """
        self._reserved_checkpoints.discard(checkpoint_path)


#: What a Spark checkpoint directory contains; a tree with none of these is not one.
CHECKPOINT_MARKERS = frozenset({"offsets", "commits", "metadata"})

#: What a hybrid pipeline's streaming phase added to its name up to Ducta 0.3.
OLD_HYBRID_SUFFIX = "__streaming"


def is_hybrid_pipeline(context: Any, pipeline_name: str) -> bool:
    pipelines = get_context_value(context, "pipelines_config", {})
    config = pipelines.get(pipeline_name) if isinstance(pipelines, dict) else None
    kind = config.get("type") if isinstance(config, dict) else None
    return str(getattr(kind, "value", kind)).lower() == "hybrid"


def folder_names(path: str, spark: Any = None) -> Optional[List[str]]:
    """The names in the folder *path* (empty when it does not exist).

    A cloud folder is listed through *spark*'s Hadoop filesystem; ``None`` when that is
    not possible (no session, Spark Connect, no access): unknown, not empty.
    """
    if not CheckpointManager.is_cloud_path(path):
        local = Path(path[len("file://") :] if path.startswith("file://") else path)
        return os.listdir(local) if local.is_dir() else []
    if spark is None:
        return None
    from ducta.spark_jvm import hadoop_configuration, jvm

    try:
        gateway, conf = jvm(spark), hadoop_configuration(spark)
        if gateway is None or conf is None:
            return None
        folder = gateway.org.apache.hadoop.fs.Path(path)
        fs = folder.getFileSystem(conf)
        if not fs.exists(folder):
            return []
        return [str(entry.getPath().getName()) for entry in fs.listStatus(folder)]
    except Exception as e:  # noqa: BLE001 — logged: a folder that cannot be listed is unknown
        logger.debug("Could not list '{}': {}", path, e)
        return None


def _batch_names(names: Optional[List[str]]) -> Optional[bool]:
    if names is None:
        return None
    return any(n.split(".", 1)[0].isdigit() for n in names)


def has_batches(checkpoint: str, spark: Any = None) -> Optional[bool]:
    """Whether the checkpoint has started any batch (``None``: cannot tell)."""
    return _batch_names(folder_names(f"{checkpoint.rstrip('/')}/offsets", spark))


def logs_batches(sink_log: str, spark: Any = None) -> Optional[bool]:
    """Whether a file sink's ``_spark_metadata`` lists any batch (``None``: cannot tell)."""
    return _batch_names(folder_names(sink_log, spark))


def looks_like_checkpoint_tree(directory: Any) -> bool:
    """Whether *directory* holds Spark checkpoint data, or no data at all.

    A tree of empty folders (a checkpoint directory created for a query that
    failed before writing anything) qualifies; one with files that are not a
    checkpoint's does not.
    """
    has_files = False
    for _root, dirs, files in os.walk(directory):
        if CHECKPOINT_MARKERS & (set(dirs) | set(files)):
            return True  # stops at the first marker, so a real checkpoint is cheap
        has_files = has_files or bool(files)
    return not has_files


class _CheckpointCleanupMixin:
    """``StreamingPipelineManager.clear_pipeline_checkpoints``: find a pipeline's
    checkpoint trees and delete them, refusing while any of its queries run."""

    if TYPE_CHECKING:
        context: Any
        query_manager: Any
        _lock: Any
        _running_pipelines: Dict[str, Dict[str, Any]]

        def _get_node_config(self, node_config: Any, idx: int) -> Dict[str, Any]: ...
        def _has_live_queries(self, execution_id: str) -> bool: ...
        def is_query_active(self, execution_id: str) -> bool: ...

    _CHECKPOINT_MARKERS = CHECKPOINT_MARKERS

    def _checkpoint_bases_for(self, pipeline_name: str) -> List[str]:
        """Every base directory under which *pipeline_name*'s checkpoints can live.

        The project-wide default, plus each node's own ``streaming.checkpoint_location``
        (a node's value is a base too: the pipeline and node names are appended).
        """
        bases: List[str] = []

        def add(base: Any) -> None:
            if isinstance(base, str) and base and base not in bases:
                bases.append(base)

        try:
            add(self.query_manager._determine_checkpoint_base(None))
        except Exception:  # noqa: BLE001 — ignored: one query's failure must not stop the stream manager
            pass  # no project-wide default configured; node-level ones may exist

        configs: List[Any] = []
        with self._lock:
            configs.extend(
                info.get("pipeline_config")
                for info in self._running_pipelines.values()
                if info.get("pipeline_name") == pipeline_name
            )
        defined = (get_context_value(self.context, "pipelines_config", {}) or {}).get(pipeline_name)
        configs.append(defined)

        for config in configs:
            if not isinstance(config, dict):
                continue
            for idx, node in enumerate(config.get("nodes", []) or []):
                try:
                    resolved = self._get_node_config(node, idx)
                except Exception:  # noqa: BLE001 — skipped: one query's failure must not stop the stream manager
                    continue
                add(((resolved.get("streaming") or {}).get("checkpoint_location")))
        return bases

    def _looks_like_checkpoint_tree(self, directory: Any) -> bool:
        """See :func:`looks_like_checkpoint_tree`."""
        return looks_like_checkpoint_tree(directory)

    def clear_pipeline_checkpoints(self, pipeline_name: str) -> Dict[str, Any]:
        """Clear all checkpoint directories for a given pipeline.

        Covers the project default and every node-level ``checkpoint_location``.
        Checkpoints on cloud storage are not deleted (this manager does not
        reach it); they are listed under ``manual`` for the caller to remove.
        """
        try:
            with self._lock:
                candidates = [
                    eid
                    for eid, info in self._running_pipelines.items()
                    if info.get("pipeline_name") == pipeline_name
                ]
            # Any execution with a query still up, whatever its status says (a
            # "stopped" one whose stop failed for a query still writes there).
            active = [
                eid
                for eid in candidates
                if self.is_query_active(eid) or self._has_live_queries(eid)
            ]
            if active:
                return {
                    "status": "error",
                    "message": (
                        f"Refusing to clear checkpoints: pipeline '{pipeline_name}' has "
                        f"active execution(s) {active}. Stop them first."
                    ),
                }

            bases = self._checkpoint_bases_for(pipeline_name)
            if not bases:
                return {"status": "error", "message": "Could not determine checkpoint base"}

            names = [pipeline_name]
            if is_hybrid_pipeline(self.context, pipeline_name):
                names.append(pipeline_name + OLD_HYBRID_SUFFIX)  # resumed from when present
            folders = [self.query_manager._sanitize_path_component(n) for n in names]
            cleared: List[str] = []
            manual: List[str] = []
            refused: List[str] = []

            for base, safe_pipeline in ((b, f) for b in bases for f in folders):
                if CheckpointManager.is_cloud_path(base):
                    manual.append(f"{base.rstrip('/')}/{safe_pipeline}")
                    continue
                local_base = base[len("file://") :] if base.startswith("file://") else base
                base_resolved = Path(local_base).resolve()
                target = (base_resolved / safe_pipeline).resolve()

                # Containment check: the resolved target must live strictly under the
                # checkpoint base. Defends against traversal even if sanitisation changes.
                if base_resolved not in target.parents:
                    refused.append(f"{target} (outside its checkpoint base)")
                    continue
                if not target.exists():
                    continue
                # Defense in depth: only a directory that holds checkpoint data (or
                # nothing at all) is deleted.
                if not self._looks_like_checkpoint_tree(target):
                    refused.append(f"{target} (does not look like a checkpoint directory)")
                    continue
                shutil.rmtree(target)
                cleared.append(str(target))
                logger.info(f"Cleared checkpoints for pipeline '{pipeline_name}' at {target}")

            result: Dict[str, Any] = {"cleared": cleared}
            if manual:
                result["manual"] = manual
            if refused:
                result["refused"] = refused

            if refused or (manual and not cleared):
                problems = refused + [f"{m} (cloud storage: delete it manually)" for m in manual]
                result.update(
                    status="error",
                    message=f"Could not clear every checkpoint of '{pipeline_name}': {problems}",
                )
            elif cleared:
                suffix = f" Delete these on cloud storage yourself: {manual}." if manual else ""
                result.update(
                    status="success",
                    message=f"Cleared all checkpoints for pipeline '{pipeline_name}'.{suffix}",
                    path=cleared[0],
                )
            else:
                result.update(
                    status="success",
                    message=f"No checkpoint directory found for pipeline '{pipeline_name}'",
                    path=str((Path(bases[0]) / safe_pipeline)),
                )
            return result

        except Exception as e:  # noqa: BLE001 — logged: one query's failure must not stop the stream manager
            logger.error(f"Failed to clear checkpoints for '{pipeline_name}': {e}")
            return {"status": "error", "message": str(e)}
