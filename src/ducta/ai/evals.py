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

How well a model drafts for Ducta, measured: ``ducta ai eval``.

Every case runs on a fresh copy of the ``medallion_basic`` template (the
``shop`` project: one ``etl`` pipeline, no data of yours) in a temporary
folder that is deleted afterwards. Nothing is applied anywhere. A case passes
when Ducta's own checks say so — a draft that validates and has what the case
expects, a review or explanation the model answered readably — so the result
does not depend on anyone's judgement and can be compared across models and
prompt versions (each result records ``prompt_version``).

A run the model never answered (unreachable, timed out, rate-limited: an
:class:`~ducta.ai.errors.AIProviderError`) says nothing about the model's work:
its case is an *error*, not a failure, and stays out of the pass rate.

A model does not answer the same way twice, so a case can run ``repeat``
times, each on its own copy: it passes only when every run does, and one that
passes some runs is *flaky*. Every report is kept in ``~/.ducta/ai/evals/``
(``DUCTA_HOME``), the CLI's and the server's alike, so two models — or two
versions of Ducta's prompts — can be compared later (:func:`compare`).

The template itself goes to the model, so with a remote provider the CLI and
the API ask before it runs. No project is read, so a project's ``ai:`` policy
does not apply.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from ducta import state
from ducta.ai.drafts import Draft, add_usage
from ducta.ai.errors import (
    AICancelledError,
    AIConfigError,
    AIError,
    AINotFoundError,
    AIProviderError,
)
from ducta.ai.providers import LLMProvider
from ducta.ai.store import now, write_json

#: The template every case starts from.
TEMPLATE = "medallion_basic"
#: Reports kept in the history (the oldest are removed first).
MAX_REPORTS = 50
#: Most runs per case.
MAX_REPEAT = 10
#: The kinds that end in a draft (they count attempts).
DRAFT_KINDS = ("new", "fix", "extend", "revise", "architect", "intent")


@dataclass(frozen=True)
class EvalCase:
    id: str
    #: ``new``, ``fix``, ``extend``, ``revise``, ``architect``, ``intent``, ``review``
    #: or ``explain``.
    kind: str
    #: What the model is asked: a request (``new``, ``extend``, ``revise``,
    #: ``architect``), a note (``fix``), unused otherwise.
    prompt: str = ""
    #: The pipeline a ``fix``, ``extend`` or ``review`` is about.
    pipeline: str = "etl"
    #: Text replacements in the project's files before the case runs (how a fix is broken).
    breaks: Dict[str, Sequence[str]] = field(default_factory=dict)
    #: Text the drafted pipeline file must contain (``new``, ``extend``, ``revise``).
    expect: Sequence[str] = ()
    #: ``revise``: the change asked for after the first draft.
    note: str = ""
    #: What the case is about, in a few words (the web app lists it).
    about: str = ""
    #: Where ``expect`` must appear: ``pipeline`` (its YAML) or ``any`` file of the
    #: draft — a column a revision adds lives in the code, not in the YAML.
    expect_in: str = "pipeline"
    #: ``architect``: the answer given once when the model asks questions first
    #: (as a person answers them in the web app), instead of failing the case.
    answers: str = ""
    #: Text added to the project before the case runs (path → text; appended when
    #: the file exists): an ``intent`` case's intent file and its output's catalog entry.
    files: Dict[str, str] = field(default_factory=dict)
    #: The template the case's project is made from.
    template: str = TEMPLATE


#: The streaming template's silver node, as written, and with ``checkpoint_location``
#: moved inside ``output`` — where a query setting is refused.
_STREAM_SINK = (
    "        path: ${paths.output}/${env}/silver/events\n"
    "      streaming:\n"
    "        checkpoint_location: ${paths.output}/${env}/_ckpt/clean_events\n"
)
_STREAM_SINK_BROKEN = (
    "        path: ${paths.output}/${env}/silver/events\n"
    "        checkpoint_location: ${paths.output}/${env}/_ckpt/clean_events\n"
)
#: The medallion template's gold checks, inline.
_LOAD_CHECKS = (
    "    quality:\n      checks:\n        empty_dataset: true\n        row_count: {min: 1}\n"
)

CASES: List[EvalCase] = [
    EvalCase(
        "new-gold-daily",
        "new",
        "the total amount per order_date, from silver.etl.clean_data",
        expect=("silver.etl.clean_data",),
        about="an intent: the amount per order_date",
    ),
    EvalCase(
        "new-silver-filter",
        "new",
        "only the orders with an amount above 100, from bronze.etl.raw_data",
        expect=("bronze.etl.raw_data",),
        about="an intent: the orders above 100",
    ),
    EvalCase(
        "new-spanish",
        "new",
        "cuántos pedidos hay por categoría, a partir de silver.etl.clean_data",
        expect=("silver.etl.clean_data",),
        about="the same kind of request, asked in Spanish",
    ),
    EvalCase(
        "fix-wrong-dataset",
        "fix",
        breaks={
            "pipelines/etl.yaml": (
                "inputs: {raw_data: bronze.etl.raw_data}",
                "inputs: {raw_data: bronze.etl.raw_dta}",
            )
        },
        about="an input names a dataset that does not exist",
    ),
    EvalCase(
        "fix-missing-function",
        "fix",
        breaks={
            "pipelines/etl.yaml": ("run: pipelines.etl:load\n", "run: pipelines.etl:load_data\n")
        },
        about="a node runs a function that is not there",
    ),
    EvalCase(
        "fix-stream-setting",
        "fix",
        breaks={"pipelines/events_stream.yaml": (_STREAM_SINK, _STREAM_SINK_BROKEN)},
        about="a stream's checkpoint written inside its output",
        pipeline="events_stream",
        template="streaming_basic",
    ),
    EvalCase(
        "fix-quality-file",
        "fix",
        breaks={"pipelines/etl.yaml": (_LOAD_CHECKS, "")},
        files={
            "quality/pipelines/etl.yaml": "load:\n  quality:\n    checks:\n"
            "      empty_dataset: true\n      row_count: {mni: 1}\n"
        },
        about="a misspelt check in the pipeline's quality file",
    ),
    EvalCase(
        "extend-stream-node",
        "extend",
        "a stream node that reads the silver events and keeps only the category 'books', "
        "written as parquet",
        expect=("kind: stream",),
        about="a new stream node in a streaming pipeline",
        pipeline="events_stream",
        template="streaming_basic",
    ),
    EvalCase(
        "extend-add-node",
        "extend",
        "a node that counts the orders per category, reading silver.etl.clean_data",
        expect=("silver.etl.clean_data",),
        about="a new node, the existing ones left as they are",
    ),
    EvalCase(
        "revise-draft",
        "revise",
        "the total amount per order_date, from silver.etl.clean_data",
        expect=("order_count",),
        note="also count the orders of each day, in a column named order_count",
        about="a draft changed with a note (add order_count)",
        expect_in="any",
    ),
    EvalCase(
        "architect-plan",
        "architect",
        "a gold pipeline that sums the amount per category from silver.etl.clean_data",
        about="a blueprint for the amount per category",
        answers="Use your best judgement for every open point (names, keys, grain) and say "
        "what you assumed; do not ask again.",
    ),
    EvalCase(
        "intent-category-totals",
        "intent",
        pipeline="category_totals",
        files={
            "catalog.yaml": "gold.etl.category_totals:\n"
            "  description: Orders and amount per category\n",
            "intents/category_totals.intent.yaml": """\
intent: 1
want: >
  One row per category with how many orders it has and their total amount.
  An order with a missing or non-positive amount does not count.
from: [source_data]
produces: gold.etl.category_totals
grain: [category]
columns:
  category:     {type: string, not_null: true}
  orders:       {type: bigint, min: 1}
  total_amount: {type: "decimal(12,2)", min: 0, tolerance: 0.01}
rules:
  row_count: {min: 1}
examples:
  - name: two orders of one category add up
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 10.5, order_date: 2025-01-02}
        - {order_id: 2, category: toys, amount: 4.5, order_date: 2025-01-03}
    expect:
      - {category: toys, orders: 2, total_amount: 15.00}
  - name: a missing or negative amount does not count
    given:
      source_data:
        - {order_id: 3, category: home, amount: null, order_date: 2025-01-02}
        - {order_id: 4, category: home, amount: -3.0, order_date: 2025-01-02}
        - {order_id: 5, category: home, amount: 7.0, order_date: 2025-01-02}
    expect:
      - {category: home, orders: 1, total_amount: 7.00}
""",
        },
        about="compile an intent: totals per category, proved on examples and data",
    ),
    EvalCase(
        "intent-daily-unique",
        "intent",
        pipeline="daily_unique_orders",
        files={
            "catalog.yaml": "gold.etl.daily_unique_orders:\n"
            "  description: Distinct orders per day\n",
            "intents/daily_unique_orders.intent.yaml": """\
intent: 1
want: >
  How many distinct orders there are per order_date. An order_id that appears
  twice on a day counts once.
from: [source_data]
produces: gold.etl.daily_unique_orders
grain: [order_date]
columns:
  order_date: {type: date, not_null: true}
  orders:     {type: bigint, min: 1}
examples:
  - name: a repeated order counts once
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 10.0, order_date: 2025-01-02}
        - {order_id: 1, category: toys, amount: 10.0, order_date: 2025-01-02}
        - {order_id: 2, category: home, amount: 5.0, order_date: 2025-01-02}
    expect:
      - {order_date: 2025-01-02, orders: 2}
  - name: each day has its own row
    given:
      source_data:
        - {order_id: 3, category: toys, amount: 1.0, order_date: 2025-01-03}
        - {order_id: 4, category: toys, amount: 1.0, order_date: 2025-01-04}
    expect:
      - {order_date: 2025-01-03, orders: 1}
      - {order_date: 2025-01-04, orders: 1}
""",
        },
        about="compile an intent: distinct orders per day",
    ),
    EvalCase(
        "intent-run-window",
        "intent",
        pipeline="window_amount",
        files={
            "catalog.yaml": "gold.etl.window_amount:\n"
            "  description: Amount per day inside the run window\n",
            "intents/window_amount.intent.yaml": """\
intent: 1
want: >
  The total amount per order_date, only for the days inside the run window
  (from start_date to end_date, both included).
from: [source_data]
produces: gold.etl.window_amount
grain: [order_date]
requires_dates: true
columns:
  order_date:   {type: date, not_null: true}
  total_amount: {type: double, tolerance: 0.01}
examples:
  - name: days outside the window are left out
    start_date: 2025-01-02
    end_date: 2025-01-03
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 5.0, order_date: 2025-01-01}
        - {order_id: 2, category: toys, amount: 2.0, order_date: 2025-01-02}
        - {order_id: 3, category: home, amount: 3.0, order_date: 2025-01-02}
        - {order_id: 4, category: home, amount: 4.0, order_date: 2025-01-03}
        - {order_id: 5, category: home, amount: 9.0, order_date: 2025-01-04}
    expect:
      - {order_date: 2025-01-02, total_amount: 5.0}
      - {order_date: 2025-01-03, total_amount: 4.0}
""",
        },
        about="compile an intent: a run window (requires_dates)",
    ),
    EvalCase(
        "intent-two-inputs",
        "intent",
        pipeline="amount_per_group",
        files={
            "data/category_groups.csv": "category,group_name\ntoys,leisure\nbooks,leisure\n"
            "home,household\n",
            "catalog.yaml": "category_groups:\n"
            "  description: The group each category belongs to\n"
            "  format: csv\n"
            "  path: data/category_groups.csv\n"
            "  options: {header: true}\n"
            "gold.etl.amount_per_group:\n"
            "  description: Amount per category group\n",
            "intents/amount_per_group.intent.yaml": """\
intent: 1
want: >
  The total amount per category group: each order's category is looked up in
  category_groups. A category with no group goes to the group 'other'.
from: [source_data, category_groups]
produces: gold.etl.amount_per_group
grain: [group_name]
columns:
  group_name:   {type: string, not_null: true}
  total_amount: {type: double, tolerance: 0.01}
examples:
  - name: categories of one group add up, an unknown one is other
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 2.0, order_date: 2025-01-02}
        - {order_id: 2, category: books, amount: 3.0, order_date: 2025-01-02}
        - {order_id: 3, category: home, amount: 4.0, order_date: 2025-01-02}
        - {order_id: 4, category: garden, amount: 1.5, order_date: 2025-01-02}
      category_groups:
        - {category: toys, group_name: leisure}
        - {category: books, group_name: leisure}
        - {category: home, group_name: household}
    expect:
      - {group_name: leisure, total_amount: 5.0}
      - {group_name: household, total_amount: 4.0}
      - {group_name: other, total_amount: 1.5}
""",
        },
        about="compile an intent: two inputs joined, a default for no match",
    ),
    EvalCase(
        "intent-latest-per-order",
        "intent",
        pipeline="latest_orders",
        files={
            "catalog.yaml": "silver.etl.latest_orders:\n"
            "  description: The latest row of each order\n",
            "intents/latest_orders.intent.yaml": """\
intent: 1
want: >
  One row per order_id: the row with the latest order_date. Keep the columns
  order_id, category, amount and order_date.
from: [source_data]
produces: silver.etl.latest_orders
grain: [order_id]
columns:
  order_id:   {not_null: true}
  category:   {type: string}
  amount:     {type: double}
  order_date: {type: date, not_null: true}
examples:
  - name: the later row of an order wins
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 10.0, order_date: 2025-01-02}
        - {order_id: 1, category: toys, amount: 12.0, order_date: 2025-01-05}
        - {order_id: 2, category: home, amount: 3.0, order_date: 2025-01-03}
    expect:
      - {order_id: 1, category: toys, amount: 12.0, order_date: 2025-01-05}
      - {order_id: 2, category: home, amount: 3.0, order_date: 2025-01-03}
""",
        },
        about="compile an intent: keep the latest row per key",
    ),
    EvalCase(
        "intent-share-of-total",
        "intent",
        pipeline="category_share",
        files={
            "catalog.yaml": "gold.etl.category_share:\n"
            "  description: Each category's share of the total amount\n",
            "intents/category_share.intent.yaml": """\
intent: 1
want: >
  For each category, its share of the total amount of all orders, as a
  fraction between 0 and 1 (share), with the category's amount (amount).
from: [source_data]
produces: gold.etl.category_share
grain: [category]
columns:
  category: {type: string, not_null: true}
  amount:   {type: double, tolerance: 0.01}
  share:    {type: double, min: 0, max: 1, tolerance: 0.001}
examples:
  - name: shares add up to one
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 30.0, order_date: 2025-01-02}
        - {order_id: 2, category: toys, amount: 10.0, order_date: 2025-01-02}
        - {order_id: 3, category: home, amount: 60.0, order_date: 2025-01-02}
    expect:
      - {category: toys, amount: 40.0, share: 0.4}
      - {category: home, amount: 60.0, share: 0.6}
""",
        },
        about="compile an intent: a share of the total (a window over all rows)",
    ),
    EvalCase(
        "intent-unknown-category",
        "intent",
        pipeline="orders_by_category",
        files={
            "catalog.yaml": "gold.etl.orders_by_category:\n"
            "  description: Orders per category, a missing one as unknown\n",
            "intents/orders_by_category.intent.yaml": """\
intent: 1
want: >
  How many orders each category has. An order with a missing or blank
  category counts under the category 'unknown'.
from: [source_data]
produces: gold.etl.orders_by_category
grain: [category]
columns:
  category: {type: string, not_null: true}
  orders:   {type: bigint, min: 1}
examples:
  - name: missing and blank categories are unknown
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 1.0, order_date: 2025-01-02}
        - {order_id: 2, category: null, amount: 1.0, order_date: 2025-01-02}
        - {order_id: 3, category: " ", amount: 1.0, order_date: 2025-01-02}
    expect:
      - {category: toys, orders: 1}
      - {category: unknown, orders: 2}
""",
        },
        about="compile an intent: a default for missing values",
    ),
    EvalCase(
        "intent-empty-result",
        "intent",
        pipeline="big_orders",
        files={
            "catalog.yaml": "gold.etl.big_orders:\n"
            "  description: Orders with an amount of 1000 or more\n",
            "intents/big_orders.intent.yaml": """\
intent: 1
want: >
  The orders with an amount of 1000 or more, with order_id, category and amount.
from: [source_data]
produces: gold.etl.big_orders
grain: [order_id]
columns:
  order_id: {not_null: true}
  category: {type: string}
  amount:   {type: double, min: 1000}
examples:
  - name: only big orders pass
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 1000.0, order_date: 2025-01-02}
        - {order_id: 2, category: home, amount: 999.99, order_date: 2025-01-02}
    expect:
      - {order_id: 1, category: toys, amount: 1000.0}
  - name: no big order gives no row
    given:
      source_data:
        - {order_id: 3, category: toys, amount: 5.0, order_date: 2025-01-02}
    expect: []
""",
        },
        about="compile an intent: a boundary and an empty result",
    ),
    EvalCase(
        "intent-stream-enrich",
        "intent",
        pipeline="order_events_grouped",
        files={
            "data/order_events/a.json": '{"order_id": "1", "category": "toys", "amount": 2.0, '
            '"ts": "2025-01-02 10:00:00"}\n',
            "data/category_groups.csv": "category,group_name\ntoys,leisure\nhome,household\n",
            "catalog.yaml": "raw.etl.order_events:\n"
            "  description: Orders as they arrive\n"
            "  format: json\n"
            "  path: data/order_events\n"
            "  schema: order_id STRING, category STRING, amount DOUBLE, ts TIMESTAMP\n"
            "category_groups:\n"
            "  description: The group each category belongs to\n"
            "  format: csv\n"
            "  path: data/category_groups.csv\n"
            "  options: {header: true}\n"
            "bronze.etl.order_events_grouped:\n"
            "  description: Valid orders with their category group, as they arrive\n",
            "intents/order_events_grouped.intent.yaml": """\
intent: 1
type: streaming
want: >
  Each arriving order with a positive amount, with the group of its category
  (looked up in category_groups; 'other' when the category has none).
from: [raw.etl.order_events, category_groups]
produces: bronze.etl.order_events_grouped
columns:
  order_id:   {type: string, not_null: true}
  group_name: {type: string, not_null: true}
  amount:     {type: double, min: 0}
examples:
  - name: a refund is dropped, an unknown category is other
    given:
      raw.etl.order_events:
        - {order_id: "1", category: toys, amount: 2.0, ts: "2025-01-02 10:00:00"}
        - {order_id: "2", category: toys, amount: -2.0, ts: "2025-01-02 10:01:00"}
        - {order_id: "3", category: garden, amount: 1.5, ts: "2025-01-02 10:02:00"}
      category_groups:
        - {category: toys, group_name: leisure}
    expect:
      - {order_id: "1", group_name: leisure, amount: 2.0}
      - {order_id: "3", group_name: other, amount: 1.5}
""",
        },
        about="compile a streaming intent: filter and enrich with a lookup",
    ),
    EvalCase(
        "intent-ml-features",
        "intent",
        pipeline="category_features",
        files={
            "catalog.yaml": "ml.etl.category_features:\n"
            "  description: Model features per category\n"
            "  format: parquet\n",
            "intents/category_features.intent.yaml": """\
intent: 1
type: ml
want: >
  Features per category for a model: how many orders it has and their
  average amount. Orders with no amount do not count.
from: [source_data]
produces: ml.etl.category_features
grain: [category]
columns:
  category:    {type: string, not_null: true}
  order_count: {type: bigint, min: 0}
  avg_amount:  {type: double, tolerance: 0.01}
examples:
  - name: orders without an amount are left out
    given:
      source_data:
        - {order_id: 1, category: toys, amount: 2.0, order_date: 2025-01-02}
        - {order_id: 2, category: toys, amount: 4.0, order_date: 2025-01-02}
        - {order_id: 3, category: toys, amount: null, order_date: 2025-01-02}
    expect:
      - {category: toys, order_count: 2, avg_amount: 3.0}
""",
        },
        about="compile an ML features intent (feature_engineering)",
    ),
    EvalCase("review-pipeline", "review", about="review the etl pipeline"),
    EvalCase("explain-keyerror", "explain", about="explain a KeyError in transform"),
]

#: The failure ``explain-keyerror`` explains: what Ducta's diagnosis of it would say.
_DIAGNOSIS = {
    "kind": "code",
    "title": "KeyError in node transform",
    "message": "KeyError: 'amount_usd'",
    "node": "transform",
}
_ERROR = (
    "Traceback (most recent call last):\n"
    '  File "pipelines/etl.py", in transform\n'
    "    df = df[df['amount_usd'] > 0]\n"
    "KeyError: 'amount_usd'\n"
)


@dataclass
class EvalResult:
    case: str
    kind: str
    passed: bool
    seconds: float
    #: Validation attempts, added up over the runs (drafts only).
    attempts: int = 0
    usage: Dict[str, int] = field(default_factory=dict)
    prompt_version: str = ""
    #: Why it did not pass, in Ducta's words (the first few).
    misses: List[str] = field(default_factory=list)
    #: How many times the case ran, and how many of those passed.
    runs: int = 1
    passes: int = 0
    #: Runs the model never answered (:class:`AIProviderError`): neither passed nor failed.
    errors: int = 0

    @property
    def failures(self) -> int:
        return max(0, self.runs - self.passes - self.errors)

    @property
    def status(self) -> str:
        """``passed``; ``failed`` when a run's answer fell short; ``error`` when the
        model left a run unanswered and none fell short — nothing was measured."""
        if self.passed:
            return "passed"
        return "failed" if self.failures else "error"

    @property
    def flaky(self) -> bool:
        return 0 < self.passes < self.runs and self.failures > 0


@dataclass
class EvalReport:
    provider: str
    model: str
    created_at: str
    results: List[EvalResult]
    repeat: int = 1
    #: The name it is kept under in the history (empty until saved).
    id: str = ""
    #: Who ran it: ``cli`` or ``server`` (empty in a report from before it was recorded).
    source: str = ""

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    def summary(self) -> Dict[str, Any]:
        drafts = [r for r in self.results if r.kind in DRAFT_KINDS]
        draft_runs = sum(r.runs for r in drafts)
        errors = [r.case for r in self.results if r.status == "error"]
        measured = len(self.results) - len(errors)
        return {
            "passed": self.passed,
            "total": len(self.results),
            # Out of the cases the model answered: an unanswered one measures nothing.
            "measured": measured,
            "errors": errors,
            "pass_rate": round(self.passed / measured, 3) if measured else 0.0,
            "flaky": [r.case for r in self.results if r.flaky],
            "mean_attempts": (
                round(sum(r.attempts for r in drafts) / draft_runs, 2) if draft_runs else 0.0
            ),
            "seconds": round(sum(r.seconds for r in self.results), 1),
            "usage": add_usage(*(r.usage for r in self.results)),
        }

    def to_dict(self) -> Dict[str, Any]:
        out = asdict(self)
        for row, result in zip(out["results"], self.results, strict=True):
            row["status"] = result.status
        out["summary"] = self.summary()
        return out

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvalReport":
        known = set(EvalResult.__dataclass_fields__)
        results = [
            EvalResult(**{k: v for k, v in r.items() if k in known})
            for r in data.get("results") or []
        ]
        return cls(
            provider=str(data.get("provider") or ""),
            model=str(data.get("model") or ""),
            created_at=str(data.get("created_at") or ""),
            results=results,
            repeat=int(data.get("repeat") or 1),
            id=str(data.get("id") or ""),
            source=str(data.get("source") or ""),
        )

    def head(self) -> Dict[str, Any]:
        """What a list of reports shows: who, when, and how it went."""
        summary = self.summary()
        return {
            "id": self.id,
            "provider": self.provider,
            "model": self.model,
            "created_at": self.created_at,
            "repeat": self.repeat,
            "source": self.source,
            "cases": [r.case for r in self.results],
            **{
                k: summary[k]
                for k in ("passed", "total", "measured", "errors", "pass_rate", "flaky", "usage")
            },
        }


def select(ids: Optional[Sequence[str]] = None) -> List[EvalCase]:
    """The cases named by *ids* (all when none), refusing an unknown one."""
    if not ids:
        return list(CASES)
    known = {c.id: c for c in CASES}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise AIConfigError(
            f"Unknown eval case(s): {', '.join(unknown)}. Cases: {', '.join(known)}"
        )
    return [known[i] for i in ids]


def templates_sent(cases: Sequence[EvalCase]) -> str:
    """What an evaluation of *cases* sends to the model, for the question asked first."""
    names = sorted({c.template for c in cases})
    plural = "projects" if len(names) > 1 else "project"
    return f"Ducta's {' and '.join(names)} template {plural}"


def make_template(folder: Path, template: str = TEMPLATE) -> Path:
    """The ``shop`` project from *template*, in *folder*."""
    from ducta.console.template import TemplateCommand

    target = folder / ("shop" if template == TEMPLATE else f"shop-{template}")
    command = TemplateCommand()
    # Its "Created … / Next:" summary is for a person creating a project. Silenced
    # on this instance only: redirecting sys.stdout would silence the whole process —
    # every other request of the API server that runs an evaluation.
    command._show_success_message = lambda *args, **kwargs: None  # type: ignore[method-assign]
    code = command.handle_template_command(
        template_type=template, project_name="shop", output_path=str(target)
    )
    if code != 0 or not (target / "ducta.yaml").is_file():
        raise AIConfigError(f"The {template} template could not be created for the evaluation")
    return target


def _break(root: Path, case: EvalCase) -> None:
    for rel, text in case.files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        before = path.read_text(encoding="utf-8").rstrip("\n") + "\n\n" if path.is_file() else ""
        path.write_text(before + text, encoding="utf-8")
    for rel, (old, new) in case.breaks.items():
        path = root / rel
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise AIConfigError(f"Eval case {case.id}: '{old.strip()}' is not in {rel}")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _with_file(problem: Dict[str, Any]) -> str:
    message, rel = str(problem.get("message")), problem.get("file")
    return f"{rel}: {message}" if rel and str(rel) not in message else message


def _take_draft(result: EvalResult, draft: Draft, case: EvalCase, *, add: bool = False) -> None:
    """What *draft* says about *case*: attempts, tokens, and what keeps it from passing."""
    from ducta.ai.draft_paths import is_pipeline_file

    result.attempts += len(draft.attempts)
    result.usage = add_usage(result.usage, draft.usage) if add else draft.usage
    result.prompt_version = draft.prompt_version
    # With the file it is in: "duplicate key at line 32" alone does not say which file
    # the model wrote twice, and a failure must be readable without running it again.
    result.misses = [_with_file(p) for p in draft.blocking][:3]
    if not draft.ok and not result.misses:
        result.misses = ["the draft does not validate"]
    if case.expect_in == "any":
        where, text = "the draft", "\n".join(draft.files.values())
    elif draft.kind == "intent_spec":
        where = "the intent"
        text = "\n".join(t for rel, t in draft.files.items() if rel.endswith(".intent.yaml"))
    else:
        where = "the pipeline"
        text = "\n".join(t for rel, t in draft.files.items() if is_pipeline_file(rel))
    result.misses += [f"{where} does not mention {e}" for e in case.expect if e not in text]
    result.passed = draft.ok and not result.misses


def run_case(
    root: Path,
    case: EvalCase,
    provider: LLMProvider,
    *,
    should_stop: Optional[Callable[[], bool]] = None,
) -> EvalResult:
    """Run *case* once on the project at *root* (a copy it may change)."""
    from ducta.ai.builder import fix
    from ducta.ai.intent.draft import draft_intent
    from ducta.ai.revise import revise

    _break(root, case)
    started = time.monotonic()
    result = EvalResult(case=case.id, kind=case.kind, passed=False, seconds=0.0)
    try:
        if case.kind == "new":
            # `ducta ai new` drafts an intent (ADR-0002): the model writes no code.
            _take_draft(
                result, draft_intent(root, case.prompt, provider, should_stop=should_stop), case
            )
        elif case.kind == "fix":
            _take_draft(
                result,
                fix(root, case.pipeline, provider, note=case.prompt, should_stop=should_stop),
                case,
            )
        elif case.kind == "extend":
            from ducta.ai.extend import extend, extension_summary

            draft = extend(root, case.pipeline, case.prompt, provider, should_stop=should_stop)
            _take_draft(result, draft, case)
            if draft.ok and not extension_summary(root, draft)["nodes"]:
                result.misses.append("no node was added")
                result.passed = False
        elif case.kind == "revise":
            first = draft_intent(root, case.prompt, provider, should_stop=should_stop)
            if not first.ok:
                _take_draft(result, first, case)
                result.misses.insert(0, "the first draft does not validate")
                result.passed = False
            else:
                result.attempts = len(first.attempts)
                result.usage = first.usage
                _take_draft(
                    result,
                    revise(root, first, case.note, provider, should_stop=should_stop),
                    case,
                    add=True,
                )
        elif case.kind == "architect":
            from ducta.ai.agents.architect.design import NeedsAnswers, design

            try:
                blueprint = design(root, case.prompt, provider, should_stop=should_stop)
            except NeedsAnswers as asked:
                if not case.answers:
                    raise
                # Answered once, as a person would in the web app; asking again fails.
                note = "Answers to your questions:\n" + "\n".join(
                    f"- {q} — {case.answers}" for q in asked.questions
                )
                try:
                    blueprint = design(
                        root, case.prompt, provider, note=note, should_stop=should_stop
                    )
                except NeedsAnswers:
                    result.misses = ["asked questions again after they were answered"]
                    result.passed = False
                    blueprint = None
            if blueprint is not None:
                _take_draft(result, blueprint, case)
        elif case.kind == "intent":
            from ducta.ai.intent.compile import compile_intent

            draft = compile_intent(root, case.pipeline, provider, should_stop=should_stop)
            _take_draft(result, draft, case)
            if not draft.ok and draft.verification:
                failed = [
                    f"example '{e['name']}' failed"
                    for e in draft.verification.get("examples", [])
                    if not e.get("ok")
                ]
                result.misses = (failed + result.misses)[:3]
        elif case.kind == "review":
            from ducta.ai.pipeline_review import review_pipeline

            review = review_pipeline(root, case.pipeline, provider)
            result.usage, result.prompt_version = review.usage, review.prompt_version
            result.misses = [review.notes] if review.notes else []
            if review.dropped:
                result.misses.append(f"{review.dropped} finding(s) cited nothing real")
            result.passed = not review.notes
        elif case.kind == "explain":
            from ducta.ai.explain import explain_failure

            explanation = explain_failure(root, dict(_DIAGNOSIS), _ERROR, provider)
            result.usage, result.prompt_version = explanation.usage, explanation.prompt_version
            parts = ("What happened", "Why", "What to do")
            result.misses = [f"no '{p}' part" for p in parts if p not in explanation.text]
            if "amount_usd" not in explanation.text:
                result.misses.append("does not name the missing column")
            result.passed = not result.misses
        else:
            raise AIConfigError(f"Eval case {case.id}: unknown kind '{case.kind}'")
    except (AIConfigError, AICancelledError):
        raise
    except AIProviderError as e:
        result.misses = [_quiet(e.message)]
        result.passed = False
        result.errors = 1
    except AIError as e:
        result.misses = [e.message]
        result.passed = False
    result.passes = int(result.passed)
    result.seconds = round(time.monotonic() - started, 2)
    return result


#: Account identifiers a provider puts in its errors (``org_…``, ``proj_…``): a report is kept
#: and shown, and they say nothing about the model.
_ACCOUNT_ID = re.compile(r"\b(org|proj|project|user)[-_][A-Za-z0-9]{6,}\b")


def _quiet(message: str) -> str:
    return _ACCOUNT_ID.sub(lambda m: f"{m.group(1)}_…", message)


def _merge(runs: List[EvalResult]) -> EvalResult:
    """One result for a case that ran several times: it passes only if every run did."""
    first = runs[0]
    misses: List[str] = []
    for run in runs:
        misses += [m for m in run.misses if m not in misses]
    return EvalResult(
        case=first.case,
        kind=first.kind,
        passed=all(r.passed for r in runs),
        seconds=round(sum(r.seconds for r in runs), 2),
        attempts=sum(r.attempts for r in runs),
        usage=add_usage(*(r.usage for r in runs)),
        prompt_version=runs[-1].prompt_version,
        misses=misses[:5],
        runs=len(runs),
        passes=sum(1 for r in runs if r.passed),
        errors=sum(r.errors for r in runs),
    )


def run_eval(
    provider: LLMProvider,
    cases: Optional[Sequence[EvalCase]] = None,
    *,
    repeat: int = 1,
    on_result: Optional[Callable[[EvalResult], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> EvalReport:
    """Every case, *repeat* times, each run on its own fresh copy; nothing is kept.

    *should_stop* is asked before every run and passed on to the drafts: when
    it says so, :class:`AICancelledError` ends the evaluation (no report).
    """
    if not 1 <= repeat <= MAX_REPEAT:
        raise AIConfigError(f"--repeat goes from 1 to {MAX_REPEAT}")
    results: List[EvalResult] = []
    with tempfile.TemporaryDirectory(prefix="ducta-ai-eval-") as tmp:
        templates: Dict[str, Path] = {}
        n = 0
        for case in cases or CASES:
            runs: List[EvalResult] = []
            for _ in range(repeat):
                if should_stop and should_stop():
                    raise AICancelledError("The evaluation was stopped")
                root = Path(tmp) / f"case-{n}"
                n += 1
                if case.template not in templates:
                    templates[case.template] = make_template(Path(tmp), case.template)
                shutil.copytree(templates[case.template], root)
                runs.append(run_case(root, case, provider, should_stop=should_stop))
                shutil.rmtree(root, ignore_errors=True)
            result = _merge(runs)
            results.append(result)
            if on_result:
                on_result(result)
    return EvalReport(
        provider=provider.config.provider,
        model=provider.config.model or "",
        created_at=now(),
        results=results,
        repeat=repeat,
    )


# ── history ─────────────────────────────────────────────────────────────────


def reports_dir() -> Path:
    return state.user_dir("ai", "evals")


REPORT_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[a-z0-9._-]{1,80}\Z")


def _report_id(report: EvalReport) -> str:
    stamp = re.sub(r"[-:]", "", report.created_at.replace("+00:00", "Z"))
    slug = re.sub(r"[^a-z0-9._-]+", "-", report.model.lower()).strip("-")[:60] or "model"
    return f"{stamp}-{slug}"


def save_report(report: EvalReport) -> Path:
    """Keep *report* in the history (it gets its ``id``), dropping the oldest past
    :data:`MAX_REPORTS`."""
    folder = reports_dir()
    folder.mkdir(parents=True, exist_ok=True)
    base = _report_id(report)
    report.id, n = base, 1
    while (folder / f"{report.id}.json").exists():
        n += 1
        report.id = f"{base}-{n}"
    path = write_json(folder / f"{report.id}.json", report.to_dict())
    for old in sorted(folder.glob("*.json"))[:-MAX_REPORTS]:
        old.unlink(missing_ok=True)
    return path


def list_reports() -> List[EvalReport]:
    """The kept reports, newest first (an unreadable file is skipped)."""
    out: List[EvalReport] = []
    folder = reports_dir()
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            report = EvalReport.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue
        report.id = path.stem
        out.append(report)
    return out


def load_report(ref: str) -> EvalReport:
    """A kept report by its id, or a report file (``--out``) by its path."""
    path = reports_dir() / f"{ref}.json" if REPORT_ID.match(ref) else Path(ref).expanduser()
    if not path.is_file():
        raise AINotFoundError(f"No eval report '{ref}'. See `ducta ai eval --list`")
    try:
        report = EvalReport.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as e:
        raise AIConfigError(f"'{ref}' is not an eval report: {e}") from e
    report.id = report.id or path.stem
    return report


def previous_report(report: EvalReport) -> Optional[EvalReport]:
    """The newest kept report of the same provider and model made before *report*."""
    for other in list_reports():
        if (
            other.id != report.id
            and other.provider == report.provider
            and other.model == report.model
            and other.created_at <= report.created_at
        ):
            return other
    return None


def _score(result: Optional[EvalResult]) -> Optional[str]:
    if result is None:
        return None
    unanswered = f" ({result.errors} unanswered)" if result.errors else ""
    return f"{result.passes}/{result.runs}{unanswered}"


def compare(a: EvalReport, b: EvalReport) -> Dict[str, Any]:
    """What changed from report *a* to report *b*, case by case."""
    before = {r.case: r for r in a.results}
    after = {r.case: r for r in b.results}
    cases: List[Dict[str, Any]] = []
    for case in list(before) + [c for c in after if c not in before]:
        old, new = before.get(case), after.get(case)
        if old is None:
            change = "added"
        elif new is None:
            change = "removed"
        elif "error" in (old.status, new.status):
            change = "inconclusive"  # one side was never answered: nothing to compare
        elif new.passed and not old.passed:
            change = "gained"
        elif old.passed and not new.passed:
            change = "lost"
        else:
            change = "same"
        cases.append(
            {
                "case": case,
                "a": _score(old),
                "b": _score(new),
                "change": change,
                # Only when both are known: a case whose model never answered has none.
                "prompt_changed": bool(
                    old
                    and new
                    and old.prompt_version
                    and new.prompt_version
                    and old.prompt_version != new.prompt_version
                ),
            }
        )
    # The totals compare like with like: only the cases both reports ran. A report of
    # two cases against one of twelve said "pass rate -50%" for cases never run.
    common = [c for c in before if c in after]
    sa = replace(a, results=[before[c] for c in common]).summary()
    sb = replace(b, results=[after[c] for c in common]).summary()

    def tokens(summary: Dict[str, Any]) -> int:
        usage = summary["usage"]
        return int(usage.get("input_tokens", 0) + usage.get("output_tokens", 0))

    return {
        "a": a.head(),
        "b": b.head(),
        "cases": cases,
        "common_cases": len(common),
        "pass_rate": round(sb["pass_rate"] - sa["pass_rate"], 3),
        "mean_attempts": round(sb["mean_attempts"] - sa["mean_attempts"], 2),
        "seconds": round(sb["seconds"] - sa["seconds"], 1),
        "tokens": tokens(sb) - tokens(sa),
    }


__all__ = [
    "CASES",
    "EvalCase",
    "EvalReport",
    "EvalResult",
    "compare",
    "list_reports",
    "load_report",
    "previous_report",
    "run_case",
    "run_eval",
    "save_report",
    "select",
]
