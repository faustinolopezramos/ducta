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

Atomic file writes, the one implementation every package uses.

A file is written to a temporary file in the same folder, then swapped in with
``os.replace``: a reader sees the old content or the new one, never a half-written
file, and a crash or a full disk leaves the old file as it was. The temporary file is
removed when the write fails.

Every package may import this module, so it imports nothing from ``ducta``.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Union

PathLike = Union[str, "os.PathLike[str]"]


def atomic_write_bytes(path: PathLike, data: bytes) -> Path:
    """Write *data* to *path* atomically; create the parent folder if needed."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def atomic_write_text(path: PathLike, text: str, encoding: str = "utf-8") -> Path:
    """Write *text* to *path* atomically."""
    return atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path: PathLike, data: Any, *, indent: int = 2, **dumps: Any) -> Path:
    """Write *data* to *path* as JSON, atomically.

    ``ensure_ascii=False`` and ``default=str`` unless given: a value JSON does not know
    (a date, a path) is written as its text instead of failing the write.
    """
    dumps.setdefault("ensure_ascii", False)
    dumps.setdefault("default", str)
    return atomic_write_text(path, json.dumps(data, indent=indent, **dumps))
