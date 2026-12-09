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

Environment variables a source may not use for its credentials. Ducta has no server of
its own; whatever runs it (ducta-server's server) names its secrets here, so a connection
called ``ducta_admin`` cannot pick up ``DUCTA_ADMIN_PASSWORD`` from the process
environment. The list travels in ``DUCTA_RESERVED_ENV`` (comma separated), so child
processes see it too. Imports nothing from Ducta.
"""

from __future__ import annotations

import os
from typing import FrozenSet, Iterable

RESERVED_ENV_VAR = "DUCTA_RESERVED_ENV"


def reserved() -> FrozenSet[str]:
    """The reserved names, upper case."""
    raw = os.environ.get(RESERVED_ENV_VAR, "")
    return frozenset(n.strip().upper() for n in raw.split(",") if n.strip())


def is_reserved(name: str) -> bool:
    """Whether *name* is reserved by whatever runs Ducta."""
    return str(name).strip().upper() in reserved()


def reserve(names: Iterable[str]) -> None:
    """Add *names* to the reserved list of this process (and of the processes it starts)."""
    merged = sorted(reserved() | {str(n).strip().upper() for n in names if str(n).strip()})
    os.environ[RESERVED_ENV_VAR] = ",".join(merged)
