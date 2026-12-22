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

The project at a path, and its Context — without the CLI around it.

Worker processes and the API's deep preflight rebuild a Context from a path.
They used the CLI's ``ConfigManager``/``ContextInitializer`` for it, which tied
``core`` and ``api`` to the console layer and printed a CLI banner in places
that have no terminal. The CLI keeps those classes; everything else calls this.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Optional, Tuple, Union

from ducta.setting.exceptions import ConfigurationError
from ducta.setting.project.loader import PROJECT_FILE, find_project_root, load_project_v2

if TYPE_CHECKING:
    from ducta.setting.contexts import Context


def find_nearest_project(start: Path) -> Optional[Path]:
    """The format-2 project at ``start`` or in its nearest ancestor."""
    start = start.resolve()
    for directory in (start, *start.parents):
        root = find_project_root(directory)
        if root is not None:
            return root
    return None


def load_project_context(
    base_path: Optional[Union[str, Path]] = None,
    env: str = "base",
    *,
    chdir: bool = False,
    allow_python_config: bool = True,
) -> Tuple[Path, "Context"]:
    """``(project_root, context)`` for the project at or above *base_path* (default: cwd).

    ``allow_python_config`` is the trust boundary of :func:`load_project_v2` (the API
    server passes False).

    With ``chdir`` the process moves to the project root first, as a CLI run
    does: relative data paths and ``run: module:function`` imports resolve there.
    """
    start = Path(base_path) if base_path else Path.cwd()
    root = find_nearest_project(start)
    if root is None:
        from ducta.setting.project.reader import other_format

        raise ConfigurationError(
            other_format(start)
            or f"No Ducta project found in {start.resolve()} or above it (looked for {PROJECT_FILE})"
        )
    if chdir:
        os.chdir(root)
    return root, load_project_v2(root, env, allow_python_config)


# ── relative paths ───────────────────────────────────────────────────────────

_URI_PREFIXES = (
    "s3://", "s3a://", "s3n://", "gs://", "gcs://", "abfs://", "abfss://", "wasb://",
    "wasbs://", "adl://", "hdfs://", "dbfs:/", "file:/", "http://", "https://",
)  # fmt: skip


def _absolute(value: Any, root: Path) -> Any:
    """*value* resolved against *root* when it is a relative local path; else as it is
    (a URI, a ``${...}`` resolved later, an absolute path, not a string)."""
    if not isinstance(value, str):
        return value
    raw = value.strip()
    if not raw or raw.lower().startswith(_URI_PREFIXES) or "${" in raw:
        return value
    candidate = Path(raw)
    return str(candidate if candidate.is_absolute() else (root / candidate).resolve())


def _absolute_keys(value: Any, keys: Iterable[str], root: Path) -> None:
    keys = set(keys)
    if isinstance(value, dict):
        for key, nested in list(value.items()):
            if key in keys and isinstance(nested, str):
                value[key] = _absolute(nested, root)
            else:
                _absolute_keys(nested, keys, root)
    elif isinstance(value, list):
        for item in value:
            _absolute_keys(item, keys, root)


def absolute_paths(context: Any, project_root: Union[str, Path]) -> None:
    """Make every relative local path in *context* absolute, from *project_root*.

    A relative path in a project means "from the project root": the CLI runs there
    (``ducta`` changes to the root first). A process that runs a project from somewhere
    else (a platform serving several) calls this, since Spark resolves a relative path
    against the JVM's working directory, fixed when its first session started.
    Changes *context* in place: the project paths, the catalog's ``path``/``filepath``,
    and a stream node's inline input, output and checkpoint paths.
    """
    root = Path(project_root).resolve()
    for attr in ("input_path", "output_path"):
        value = getattr(context, attr, None)
        if isinstance(value, str):
            setattr(context, attr, _absolute(value, root))
    global_config = getattr(context, "global_config", None)
    if isinstance(global_config, dict):
        for key in ("input_path", "output_path", "model_registry_path", "mlops_path"):
            if isinstance(global_config.get(key), str):
                global_config[key] = _absolute(global_config[key], root)
    for config in (getattr(context, "input_config", None) or {}).values():
        _absolute_keys(config, ("filepath", "path"), root)
    output_keys = ("filepath", "path", "checkpointLocation", "schemaLocation")
    for config in (getattr(context, "output_config", None) or {}).values():
        _absolute_keys(config, output_keys, root)
    stream_keys = ("path", "checkpoint_location", "checkpointLocation", "schemaLocation")
    for node in (getattr(context, "nodes_config", None) or {}).values():
        # A batch node's keys name modules and datasets, not files.
        if isinstance(node, dict) and node.get("type") == "streaming":
            _absolute_keys(node, stream_keys, root)
