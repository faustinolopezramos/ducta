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

from typing import Any, List, Optional, cast


def get_context_value(context: Any, key: str, default: Any = None) -> Any:
    """Read *key* from *context*, which may be a plain dict or an attribute-based object.

    Several collaborators in this package (readers, writers, the pipeline
    manager) already duck-type ``context`` this way; this is the shared,
    single implementation of that lookup.
    """
    if isinstance(context, dict):
        return context.get(key, default)
    return getattr(context, key, default)


def get_active_env(context: Any) -> Optional[str]:
    """The context's active environment name (its ``env``)."""
    return cast(Optional[str], get_context_value(context, "env", None))


def configured_transform_modules(context: Any) -> List[str]:
    """``settings.streaming_transform_modules``: the modules whose ``register_transforms``
    runs before any stream starts (a single module path or a list)."""
    global_config = get_context_value(context, "global_config", {}) or {}
    configured = global_config.get("streaming_transform_modules") or []
    return [configured] if isinstance(configured, str) else [str(m) for m in configured]
