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

from typing import Any, Mapping, Optional, cast


def get_context_value(context: Any, key: str, default: Any = None) -> Any:
    """Read *key* from *context*, which may be a plain dict/Mapping or an
    attribute-based object.
    """
    if isinstance(context, Mapping):
        return context.get(key, default)
    return getattr(context, key, default)


def set_context_value(context: Any, key: str, value: Any) -> None:
    """Write *key* on *context*, which may be a plain dict or an
    attribute-based object. Does not catch errors — callers that need
    best-effort writes (e.g. the run ledger) wrap this themselves.
    """
    if isinstance(context, dict):
        context[key] = value
    else:
        setattr(context, key, value)


def get_active_env(context: Any) -> Optional[str]:
    """The context's active environment name (its ``env``)."""
    return cast(Optional[str], get_context_value(context, "env", None))
