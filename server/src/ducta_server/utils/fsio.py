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

from pathlib import Path
from typing import Any

from ducta.fsio import atomic_write_bytes
from ducta.fsio import atomic_write_json as _atomic_write_json

# The server's names for Ducta's one atomic-write implementation (`ducta.fsio`).


def atomic_write(path: Path, data: bytes) -> None:
    """Write *data* to *path* via a temp file in the same folder + ``os.replace``."""
    atomic_write_bytes(path, data)


def atomic_write_json(path: Path, data: Any, *, indent: int = 2) -> None:
    """Serialize *data* as JSON and write it to *path* atomically."""
    _atomic_write_json(path, data, indent=indent)
