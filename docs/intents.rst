Intents
=======

An **intent** says what one dataset must be: its inputs, its columns, the rules
it obeys and examples of rows in and the exact rows out. A model writes the code
for it **once** (``ducta compile``). Ducta then **proves** that code against the
intent, with no model, and records the proof in a lock and in every run's
certificate. Runs never call a model: they run ordinary, reviewable code.

.. code-block:: text

   intents/x.intent.yaml ──(model, once)──▶ pipelines/x.yaml (Ducta) + pipelines/x.py (model)
            │                                         │
            └── Ducta, no model: examples · types · rules on a sample ──▶ intents/x.lock.json
                                                                              │
                                                    ducta start ◀── checks the lock (no model)
                                                         │
                                                  certificate.compiled_from

Why it is built this way (ADR-0002, ``docs/adr/0002-intent-compiled-pipelines.md``):

- the model writes only the body of one function. Ducta writes the pipeline
  YAML and its quality checks itself, so they are the same every time;
- the code is proved on the examples you wrote and on a sample of the real
  inputs, in a separate process over a copy of the project. A failed example
  goes back to the model with its rows (yours). A rule that fails on real data
  goes back by name only: **real rows never reach the model**;
- the code is yours: edit it, then prove it again without a model
  (``ducta compile --verify``).

Write an intent
---------------

.. code-block:: bash

   ducta intent new daily_store_sales --from raw_sales raw_returns --produces gold.sales.daily_store_sales

Both ends must be datasets of the catalog: the intent says *what*, the catalog
says *where* (format, path), as for any other dataset.

Or let a model draft it from a description, then check its examples:

.. code-block:: bash

   ducta ai new "net sales per store and day; a return counts on its sale day"

It writes only the intent (and the catalog entry of a new output), never code;
see :doc:`ai`.

.. code-block:: yaml

   # intents/daily_store_sales.intent.yaml
   intent: 1
   want: >
     Net sales per store and calendar day of the sale. A return subtracts
     from the day of its original sale, not the day it was returned.
     Cancelled orders do not count.
   from: [raw_sales, raw_returns]
   produces: gold.sales.daily_store_sales
   grain: [store_id, sale_date]

   columns:
     store_id:   {type: string, not_null: true}
     sale_date:  {type: date,   not_null: true}
     net_amount: {type: "decimal(12,2)", min: 0, tolerance: 0.01}
     orders:     {type: bigint, min: 0}

   rules:
     freshness: {column: sale_date, max_age_hours: 30}
     row_count: {min: 1}

   examples:
     - name: a return subtracts from its sale day
       given:
         raw_sales:   [{order_id: o1, store_id: s1, ts: "2026-11-18 10:00:00", amount: 100.00, status: paid}]
         raw_returns: [{order_id: o1, ts: "2026-11-19 09:00:00", amount: 20.00}]
       expect:
         - {store_id: s1, sale_date: 2026-11-18, net_amount: 80.00, orders: 1}
     - name: cancelled orders are ignored
       given:
         raw_sales:   [{order_id: o2, store_id: s1, ts: "2026-11-18 12:00:00", amount: 50.00, status: cancelled}]
         raw_returns: []
       expect: []

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Key
     - Meaning
   * - ``want``
     - What the dataset is, in words. The only free text, and only the model reads it.
   * - ``from``
     - Input datasets of the catalog. A list names the function's parameters
       after them (``raw_sales``); a mapping ``{param: dataset}`` names them yourself.
   * - ``produces``
     - The catalog dataset it writes. Nobody else may write it.
   * - ``grain``
     - The columns that identify one row: checked as ``duplicates`` with no
       duplicate allowed.
   * - ``columns``
     - Every output column, with a Spark ``type`` (``string``, ``bigint``,
       ``decimal(12,2)``, ``date``…). ``not_null`` becomes ``null_rate``,
       ``min``/``max`` a ``range`` check. ``tolerance`` bounds a numeric
       difference when the examples are compared.
   * - ``rules``
     - Any Ducta check, in the same syntax as a node's ``quality.checks``.
       Clock-bound checks (``freshness``, ``anomaly_detection``…) run with the
       pipeline, not while compiling.
   * - ``examples``
     - Rows in (``given``, per input) and the exact rows out (``expect``). Row
       order does not count; only the columns an expected row names are
       compared. ``expect: []`` means no row. ``start_date``/``end_date`` set
       the run window for an intent with ``requires_dates: true``.
   * - ``requires_dates``
     - ``true``: the function receives ``start_date`` and ``end_date``, and
       every example must set both.

The example rows are typed like the real inputs when those can be read here
(their schema wins), so ``ts: "2026-11-18 10:00:00"`` arrives as a timestamp if
the source has a timestamp column.

Compile it with a model
-----------------------

Choose a model once (``ducta ai setup``, see :doc:`ai`), then:

.. code-block:: bash

   ducta compile daily_store_sales -e dev

.. code-block:: text

   Compiling intents/daily_store_sales.intent.yaml  · ollama/qwen2.5-coder:14b locally

     attempt 1  2 problem(s)
       Example 'a return subtracts from its sale day' failed: expected 1 row(s), got 2 ...
       The rule `range_net_amount` failed on a sample of the real inputs (870 rows) ...

     attempt 2  proved

       ✓ static   check + preflight
       ✓ examples 2/2
       ✓ rules    schema · null_rate · duplicates · range_net_amount · range_orders · row_count
                  on a sample: 870 input rows → 90 rows
       · freshness: checked when the pipeline runs

     Coverage  columns 4/4 have an expected value

     Draft 20261120-172640-2ef8fa · 2 file(s)
       + pipelines/daily_store_sales.yaml
       + pipelines/daily_store_sales.py

     [d]iff  [a]pply  [r]evise with a note  [q]uit  › a

   ✓ Applied. Lock written: intents/daily_store_sales.lock.json

``--yes`` applies without asking (CI); without a terminal and without ``--yes``
nothing is written (exit 3). ``-e`` is the environment the sample of real data
is read from (``--sample-rows``, 5000 by default); when the inputs cannot be
read there, the rules are reported as not checked on real data and the lock
says so. A draft that is not proved can still be revised
(``ducta ai revise <draft> --note "…"``) or applied with ``--force`` to finish by
hand; forced code gets no lock until ``ducta compile --verify`` proves it.

For an intent with ``requires_dates: true`` the sample is read and computed with
a run window: ``--start-date``/``--end-date`` (on ``compile`` and
``compile --verify``), or by default the one the examples span (the earliest
``start_date`` to the latest ``end_date``). The lock keeps the window used.

The proof runs in a copy of the project: the configuration and the folders the
draft writes into are copied, every other folder (``data/``, ``lib/`` helpers,
models) is linked, so large data costs nothing and code the function imports
is found. The web server proves at most as many intents at a time as it runs
AI jobs (2); more answer 429.

Write the code yourself
-----------------------

A model is optional. ``--stub`` writes the pipeline YAML and an empty function;
you write the body:

.. code-block:: bash

   ducta compile daily_store_sales --stub      # pipelines/daily_store_sales.{yaml,py}
   ducta compile --verify daily_store_sales    # prove it, write the lock (edited_by: human)

``--verify`` is also what you run after editing compiled code. It never asks a
model and exits 3 when the code is not proved (the lock is left as it was).

Keep code and intent in step
----------------------------

.. code-block:: bash

   ducta intent status          # add --deep to read the inputs' real schemas (starts Spark)

.. code-block:: text

   INTENT             STATE             SINCE LOCK                  DO
   daily_store_sales  ● in sync         —                           —
   customer_ltv       ● intent changed  want, examples              ducta compile customer_ltv
   returns_by_reason  ● code edited     pipelines/returns_by_…      ducta compile --verify returns_by_reason
   stock_snapshot     ● source changed  raw_stock: catalog entry…   ducta compile stock_snapshot

``ducta start`` makes the same check before the first node, in milliseconds and
with no model. In a **protected environment** (``prod`` by default, see
``governance.protected_environments``) it refuses to run code that no longer
answers its intent (exit 2); elsewhere it warns and runs:

.. code-block:: text

   ✗ customer_ltv was compiled from an older intent.
     since the lock: want, examples
     prod is protected, so Ducta will not run code that no longer matches its intent.
     fix:  ducta compile customer_ltv

When the pipeline runs as part of a chain (``ducta start`` with its upstream
pipelines), a protected environment refuses before the chain's **first** step,
so no upstream data is written for a run that would stop anyway.

When only the checks of an intent changed (``rules``, ``min``/``max``,
``not_null``, ``grain``) the code may still answer it: ``ducta compile --verify``
writes ``pipelines/<name>.yaml`` again from the intent (Ducta owns that file),
keeps your function, and proves it against the new checks — no model needed.

The certificate
---------------

Every run of a compiled pipeline records where its code came from (certificate
schema 1.12):

.. code-block:: json

   {
     "compiled_from": {
       "intent": "intents/daily_store_sales.intent.yaml",
       "intent_sha256": "407a9b3c…",
       "lock_sha256": "4588f537…",
       "compiler": {"provider": "ollama", "model": "qwen2.5-coder:14b", "prompt_version": "2e82aac9ddd7", "attempts": 2},
       "edited_by": "model",
       "verified_before_apply": {"ok": true, "examples": "2/2", "sample": "checked", "sample_rows": 870},
       "state": "in_sync",
       "code_matches_lock": true
     }
   }

A pipeline written by hand has no such block; its certificate is unchanged.

In the web app
--------------

**Intents** in a project's rail lists every intent with its state. One intent
shows what it asks for (want, columns, examples) beside what was proved (the
lock's examples, rules, sample and coverage, and the model that compiled it).
**Compile** opens the AI draft dialog; **Verify** proves the code again without
a model (``pipeline.write``). From the API: ``GET /api/projects/{id}/intents``,
``GET …/intents/{name}``, ``POST …/intents/{name}/verify`` and the AI job
``kind: intent_compile``.

An intent owns its files
------------------------

``pipelines/<name>.yaml`` and the intent's module are changed through the intent.
``ducta ai fix``, ``ducta ai extend``, quality proposals and Sentinel's fix
drafts refuse an intent's pipeline and point at ``ducta compile <name>`` (a new
check is a rule in the intent); documentation proposals leave its file out; and
no other draft may write those files. Editing the code by hand stays allowed:
prove it with ``ducta compile --verify <name>``.

What is not covered yet
-----------------------

- One intent compiles into one node. Several datasets are several intents.
- Batch only: no streaming intents.
- Sentinel does not yet propose a recompile when a source changes;
  ``ducta intent status --deep`` shows it.
