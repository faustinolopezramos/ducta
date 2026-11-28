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

Ducta's intents (ADR-0002): a dataset said as an intent, compiled once, proved
by Ducta without a model.

An intent (``intents/<name>.intent.yaml``) says what one dataset must be.

* :mod:`~ducta.intent.spec` — the format;
* :mod:`~ducta.intent.render` — the files Ducta writes itself;
* :mod:`~ducta.intent.verify` — the proof (examples, types, rules);
* :mod:`~ducta.intent.lock` — the lock and the intent's state;
* :mod:`~ducta.intent.guard` — what ``ducta start`` does with it.

No module here talks to a model: ``ducta start`` imports ``guard`` before every
run (lazily, from ``core.executors.facade``). Asking a model for an intent's
code (``compile``) and drafting an intent (``draft``) live in the AI layer.
"""
