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

Rich helpers for the CLI: the console and tables, or None without Rich.
"""

from typing import Any, Optional

from loguru import logger

try:
    from rich.console import Console
    from rich.table import Table

    from ducta.console.ux.rich_logger import RichLoggerManager

    _USE_RICH = True
except ImportError:
    _USE_RICH = False
    logger.debug("Rich or ducta.ux.rich_logger not available, using basic formatting")


# ── Helper functions for CLI to avoid direct Rich imports ──────────────────


def get_console() -> Optional["Console"]:
    """Get the Rich console instance, or None if Rich is unavailable."""
    if not _USE_RICH:
        return None
    return RichLoggerManager.get_console()


def create_table(title: Optional[str] = None, **kwargs: Any) -> Optional["Table"]:
    """Create a Rich Table instance, or None if Rich is unavailable.

    Args:
        title: Optional title for the table
        **kwargs: Additional arguments to pass to Table constructor

    Returns:
        A Rich Table instance or None if Rich is unavailable
    """
    if not _USE_RICH:
        return None
    return Table(title=title, **kwargs)


def require_table(title: Optional[str] = None, **kwargs: Any) -> "Table":
    """`create_table` for callers that have already established Rich is present.

    Most render paths open with a ``if console is None or not _USE_RICH: return``
    guard and then build several tables. `create_table`'s honest `Optional`
    return type cannot see that guard, so each of those builders reads as
    "might be None" and every `.add_column` after it looks like a possible
    `AttributeError` — dozens of warnings over a branch that cannot be taken,
    which is how a real one would go unnoticed. Past the guard, use this.
    """
    table = create_table(title=title, **kwargs)
    if table is None:  # pragma: no cover — unreachable past a _USE_RICH guard
        raise RuntimeError(
            "require_table() called without Rich available; check _USE_RICH "
            "(or get_console()) before building tables."
        )
    return table
