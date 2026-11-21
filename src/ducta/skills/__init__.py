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

What Ducta ships for AI assistants (Claude Code, Codex, Gemini CLI, Copilot…),
as data — nothing here runs inside Ducta:

* ``ducta/``: the skill in the open Agent Skills format (``SKILL.md``,
  ``references/``, ``scripts/``, ``assets/``).
* ``agents/``: Ducta Architect and Ducta Sentinel as subagent definitions.

``ducta skill install [--agents]`` copies them where an assistant looks for
them. Ducta's own agents (the code) are :mod:`ducta.ai.agents`.
"""
