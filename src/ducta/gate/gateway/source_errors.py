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

What landing data refuses, one class per reason (an API maps each to its own status).
"""

from __future__ import annotations


class LandError(ValueError):
    """A file, table or option that cannot be landed as given; the message says why."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class FileNotReadable(LandError):
    """The file cannot be opened as what it claims to be (a damaged workbook, no sheets)."""


class SourceUnreachable(LandError):
    """The database could not be reached or refused the request."""
