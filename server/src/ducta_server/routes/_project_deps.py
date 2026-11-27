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

Dependencies shared by the project routes (`projects` and its `project_*` modules).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from ducta_server.dependencies import NodeServiceDep, SourcePathDep
from ducta_server.services.dataset_service import DatasetService
from ducta_server.services.project import ProjectService


def _project_svc(source_path: SourcePathDep) -> ProjectService:
    return ProjectService(source_path)


ProjectServiceDep = Annotated[ProjectService, Depends(_project_svc)]


def _dataset_svc(
    source_path: SourcePathDep,
    project_svc: ProjectServiceDep,
    node_svc: NodeServiceDep,
) -> DatasetService:
    return DatasetService(source_path, project_svc, node_svc)


DatasetServiceDep = Annotated[DatasetService, Depends(_dataset_svc)]
