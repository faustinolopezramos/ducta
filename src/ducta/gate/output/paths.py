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

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from ducta.gate.base import BaseIO
from ducta.gate.constants import is_cloud_path, join_cloud_path  # noqa: F401 — re-exported
from ducta.gate.exceptions import ConfigurationError
from ducta.gate.validators import VALID_NAME_PATTERN, ConfigValidator


@dataclass
class _PathComponents:
    """Path components for output configuration."""

    table_name: str
    schema: str
    sub_folder: str = ""

    def __post_init__(self):
        self.table_name = str(self.table_name or "").strip()
        self.schema = str(self.schema or "").strip()
        self.sub_folder = str(self.sub_folder or "").strip()

        if not self.table_name or not self.schema:
            raise ConfigurationError("table_name and schema cannot be empty")

        for field_name, value in (
            ("table_name", self.table_name),
            ("schema", self.schema),
            ("sub_folder", self.sub_folder),
        ):
            if value and not VALID_NAME_PATTERN.fullmatch(value):
                raise ConfigurationError(
                    f"Invalid characters in '{field_name}': '{value}'. "
                    "Use only alphanumeric, underscores, and hyphens."
                )


def _newest_mtime(path: Path) -> Optional[float]:
    """Return the newest mtime (epoch seconds) under *path*, or None if absent."""
    if not path.exists():
        return None
    if path.is_file():
        return path.stat().st_mtime
    mtimes = [f.stat().st_mtime for f in path.rglob("*") if f.is_file()]
    return max(mtimes) if mtimes else path.stat().st_mtime


def path_has_data(path: str) -> bool:
    """True if *path* holds a completed write (file, or non-empty dir).

    ``_temporary`` is where Spark's committer works: while it exists the write has not
    been committed, or the process died before it could be.
    """
    p = Path(path)
    if not p.exists():
        return False
    if p.is_file():
        return p.stat().st_size > 0
    if p.is_dir():
        entries = list(p.iterdir())
        if not entries or (p / "_temporary").exists():
            return False
        has_part_files = any(e.name.startswith("part-") for e in entries)
        if has_part_files:
            if (p / "_SUCCESS").exists():
                return True
            delta_log = p / "_delta_log"
            return delta_log.is_dir() and any(delta_log.iterdir())
        return True
    return False


class _PathManager(BaseIO):
    """Manages path resolution and validation."""

    def __init__(self, context: Any, config_validator: ConfigValidator):
        super().__init__(context)
        self.config_validator = config_validator

    def resolve_output_path(
        self, dataset_config: Dict[str, Any], out_key: str, env: Optional[str] = None
    ) -> str:
        """Resolve complete output path.

        A declared ``filepath`` is used as-is (it is interpolated with
        ``${output_path}``/``${environment}`` at load time). It used to be
        documented and then ignored: every output went to the conventional
        ``<output_path>/<env>/<schema>/<sub_folder>/<table>`` path derived
        from its key — which is also why keys had to have exactly three parts.
        """
        declared = dataset_config.get("filepath")
        if declared and str(declared).strip():
            return str(declared).strip()
        return self.conventional_output_path(dataset_config, out_key, env)

    def conventional_output_path(
        self, dataset_config: Dict[str, Any], out_key: str, env: Optional[str] = None
    ) -> str:
        """The path derived from a ``schema.sub_folder.table`` key (no ``filepath``)."""
        parsed_key = self.config_validator.validate_output_key(out_key)

        components = _PathComponents(
            table_name=dataset_config.get("table_name", parsed_key["table_name"]),
            schema=dataset_config.get("schema", parsed_key["schema"]),
            sub_folder=dataset_config.get("sub_folder", parsed_key.get("sub_folder", "")),
        )

        output_path = self._ctx_get("output_path")
        if not output_path:
            raise ConfigurationError("output_path not configured")

        base_path = str(output_path)
        execution_mode = self._get_execution_mode()
        parts = []
        if env and execution_mode in ("local", "distributed"):
            parts.append(self.config_validator.validate_path_segment(env, "environment"))

        parts.append(components.schema)
        if components.sub_folder:
            parts.append(components.sub_folder)
        parts.append(components.table_name)

        if is_cloud_path(base_path):
            return join_cloud_path(base_path, *parts)
        return Path(base_path).joinpath(*parts).as_posix()


def dataset_location(
    context: Any, name: str, env: Optional[str] = None
) -> Tuple[Optional[str], Optional[str]]:
    """``(path, format)`` of the catalog dataset *name* as a run in *env* reads or writes it.

    A declared ``filepath`` (or an input's ``path``) as the loader resolved it; otherwise
    the conventional output path the writer derives from the key
    (``<output_path>/<env>/<schema>/<sub_folder>/<table>``). The path is None when neither
    applies (a table, an output_path not set). Raises KeyError for a name not in the catalog.
    """
    entry = (getattr(context, "output_config", {}) or {}).get(name) or (
        getattr(context, "input_config", {}) or {}
    ).get(name)
    if entry is None:
        raise KeyError(name)
    fmt = entry.get("format")
    declared = entry.get("filepath") or entry.get("path")
    if declared and str(declared).strip():
        return str(declared).strip(), fmt
    try:
        manager = _PathManager(context, ConfigValidator())
        return manager.conventional_output_path(entry, name, env), fmt
    except Exception:  # noqa: BLE001 — a key with no conventional path, no output_path
        return None, fmt
