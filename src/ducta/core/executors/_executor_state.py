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

What the mixins of :class:`~ducta.core.executors.facade.PipelineExecutor` may use of it.

Declarations only, for the type checker: ``PipelineExecutor.__init__`` sets the
attributes, and the methods are ``PipelineExecutor``'s own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, List, Optional

if TYPE_CHECKING:
    from ducta.core.executors.batch import BatchExecutor
    from ducta.core.executors.hybrid import HybridExecutor
    from ducta.core.executors.streaming import StreamingExecutor
    from ducta.core.results import PipelineRunResult
    from ducta.core.settings import CoreSettings
    from ducta.setting.contexts import Context


class _ExecutorState:
    """The state the mixins share with ``PipelineExecutor``."""

    context: "Context"
    settings: "CoreSettings"
    _batch_executor: Optional["BatchExecutor"]
    _streaming_executor: Optional["StreamingExecutor"]
    _hybrid_executor: Optional["HybridExecutor"]
    _reuse_materialized_global: bool
    _staleness_check: bool
    reused_pipelines: List[str]

    if TYPE_CHECKING:
        run_pipeline: Callable[..., "PipelineRunResult"]
        _check_chain_intents: Callable[[List[str]], None]

        @property
        def batch_executor(self) -> "BatchExecutor": ...

        @property
        def streaming_executor(self) -> "StreamingExecutor": ...
