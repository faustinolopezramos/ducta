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

The command line that runs ``ducta`` in a child process with this interpreter.
"""

from __future__ import annotations

import sys
from typing import List

_ENTRY = (
    "import sys; from ducta.console.wrapper import main; sys.argv[0] = 'ducta'; sys.exit(main())"
)


def ducta_command(*args: str) -> List[str]:
    """This interpreter running ``ducta *args``.

    ``-P``: with ``-c`` Python puts the working directory (the project) first on
    ``sys.path``, so a project file named like a standard module (``json.py``,
    ``calendar.py``) replaced it and the run died before it began — where
    ``ducta start`` itself, a console script, never sees the project there.
    """
    return [sys.executable, "-P", "-c", _ENTRY, *args]
