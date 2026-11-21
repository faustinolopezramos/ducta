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

Ducta's agents: rules decide, the model proposes.

* :mod:`ducta.ai.agents.architect` — designs a set of pipelines as a
  *blueprint* Ducta checks without a model, then builds it into one draft.
* :mod:`ducta.ai.agents.sentinel` — watches runs, opens incidents, takes the
  safe actions its policy allows outside protected environments, and leaves
  everything else as a proposal.

Intents (compiled once by a model, proved without one) are :mod:`ducta.ai.intent`.

None writes a project file on its own: what changes code is a draft,
applied by a person. The same agents as subagent definitions for other
assistants are data in :mod:`ducta.skills` (``ducta skill install --agents``).
"""
