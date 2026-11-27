AI Pipeline Builder
===================

``ducta ai`` drafts a new pipeline from a description in plain language. You
choose the model: a **local** one (Ollama, LM Studio, vLLM, llama.cpp — nothing
leaves your machine) or a **remote** one behind an API key (Anthropic, OpenAI,
or any OpenAI-compatible endpoint).

- The draft is checked by the same validation as ``ducta check`` — including its
  preflight, run without importing the draft's code — in every environment. Its
  problems go back to the model until it passes.
- A draft only **adds**: one new pipeline file, new Python modules and new
  catalog entries. Existing pipelines, code and datasets are never rewritten.
- Nothing is written until you accept the draft, and nothing is ever run or
  committed.

Install
-------

.. code-block:: bash

   pip install "ducta[ai]"

Choose a model
--------------

The choice belongs to the machine, not the project, so it is kept in
``~/.ducta/ai.toml`` (``DUCTA_HOME`` moves it) and never in ``ducta.yaml``.

.. code-block:: bash

   # Local: the server's best code model (the largest *coder*), or --model to choose
   ducta ai setup --provider ollama
   ducta ai setup --provider lmstudio --model qwen2.5-coder-14b-instruct
   ducta ai setup --provider openai_compatible --base-url http://gpu-box:8000/v1 --model my-model

   # Remote, with an API key
   ducta ai setup --provider anthropic            # claude-opus-5-5 by default
   ducta ai setup --provider openai --model <model>

   ducta ai doctor                                # configuration, key source, connection

.. list-table::
   :widths: 25 35 40
   :header-rows: 1

   * - Provider
     - Default endpoint
     - Key
   * - ``ollama``
     - ``http://localhost:11434/v1``
     - none
   * - ``lmstudio``
     - ``http://localhost:1234/v1``
     - none
   * - ``openai_compatible``
     - ``--base-url`` (required)
     - ``--api-key-env``, if it needs one
   * - ``openai``
     - ``https://api.openai.com/v1``
     - ``OPENAI_API_KEY``
   * - ``anthropic``
     - ``https://api.anthropic.com``
     - ``ANTHROPIC_API_KEY``

``DUCTA_AI_PROVIDER``, ``DUCTA_AI_MODEL`` and ``DUCTA_AI_BASE_URL`` override the
file for one shell. Other keys in ``ai.toml``: ``timeout_seconds`` (default 300
— raise it for a slow local model), ``max_attempts`` (default 3),
``context_tokens`` (Ollama's context window, default 16384),
``max_output_tokens`` (the most one answer may take; unset, the server's own
default — Anthropic's is 64000, while an OpenAI-compatible server such as Groq
may stop a reasoning model at 4096, which cuts a pipeline review off: raise it
when a message says the answer was cut off) and, for Anthropic,
``effort`` (``low`` … ``max``; ``high`` when unset, on the models that take it).
Running ``ducta ai setup`` again, or saving *Settings → AI*, changes only what
it is given: the other keys keep their values. Switching provider drops the old
provider's model, URL, key variable and effort.

With Anthropic, the instructions and the project's context are sent with prompt
caching, so the second and later attempts of a draft, and its revisions, pay a
fraction for them. With OpenAI's reasoning models, which take no
``temperature``, the request is retried once without it.

API keys
~~~~~~~~

A key is read from the variable the provider names (``ANTHROPIC_API_KEY``,
``OPENAI_API_KEY`` or ``--api-key-env``) and, failing that, from the system
keychain (macOS Keychain, Windows Credential Locker, Secret Service):

.. code-block:: bash

   ducta ai login      # asks for the key, hidden, and keeps it in the keychain
   ducta ai logout

Ducta never writes a key to a file, and ``ducta ai doctor`` shows it masked.

A key goes only to the endpoint it belongs to. A keychain key is stored for one
endpoint, and ``ANTHROPIC_API_KEY``/``OPENAI_API_KEY`` are only sent to the
provider's own API. If ``--base-url`` points elsewhere (a gateway, a proxy), name
a variable of its own with ``--api-key-env NAME``, or run ``ducta ai login``.

A keychain key is bound to the endpoint it was stored for: kept for ``openai``
it is only sent to ``api.openai.com``. Pointing a provider at another URL
(a gateway) needs a key stored for that URL — ``ducta ai login`` after
``ducta ai setup --base-url …`` — or a variable named with ``--api-key-env``.

Draft an intent
---------------

``ducta ai new`` turns a description into an **intent**: what one dataset must
be, with examples of input rows and the exact rows out (see :doc:`intents`). The
model writes **no code** here.

.. code-block:: bash

   cd my_project
   ducta ai new "paid amount per store; cancelled orders do not count"

Ducta checks every attempt without a model and sends what is wrong back: the
intent's shape, that its inputs are in the catalog, that the name is free, and
that the examples' input rows use the inputs' **real columns** (read from the
files here — names and types only, never rows; the model is told them too). A
new output dataset gets a catalog entry with its description; its format comes
from ``defaults.catalog``, else Parquet — the model does not choose where data
lives.

.. code-block:: text

   ! The examples are the contract and the model proposed them: check every row.

**Check the examples before compiling**: ``ducta compile`` writes code until
those rows come out, so a wrong example becomes wrong code that is proved.

.. code-block:: bash

   ducta ai apply 20261121-043147-f36e0f   # writes intents/<name>.intent.yaml (+ its catalog entry)
   ducta compile store_totals -e dev       # the model writes the function; Ducta proves it
   ducta ai new "..." --write              # write the intent right away (it is not compiled)
   ducta ai new "..." --output-format json

You can also write the intent yourself (``ducta intent new``) and compile it.
Several pipelines designed together are Ducta Architect (``ducta ai architect``).

Drafts are kept in ``.ducta/ai/drafts/`` (ignored by git). Drafts made by Ducta
before 0.3.0 with ``ai new`` (a pipeline and its code) can still be applied and
revised.

``apply`` refuses if any file the draft touches changed after it was made, and
validates the draft again against the project as it is now (another file may
have added a node or dataset of the same name since); ``--force`` writes it
anyway.

What a draft may add is checked too: a new catalog entry cannot point
(``path``, ``table``) at data an existing dataset already names, and one the
pipeline writes keeps its path inside the project — no absolute path, ``..``
or URI. A new module cannot take the name of a standard-library module, nor a
new top-level one the name of an installed package.
Then check and run it as any other pipeline: ``ducta config validate``, a run in
``dev``, and a commit of your own.

Add nodes to a pipeline
-----------------------

``ducta ai extend`` continues an existing pipeline: the model reads its file and
the code its nodes run, whole, and adds what you describe — new nodes, new
functions (in a module the pipeline already runs, or a new one) and new
datasets. It answers with only what it adds; Ducta puts the new nodes, imports
and functions into the files as they are (an answer that repeats a file whole is
taken too).

.. code-block:: bash

   ducta ai extend silver.sales "after clean_orders, one row per customer (latest order wins)"
   ducta ai apply <draft>

**Existing nodes stay as they are.** Ducta checks it without a model: every
existing node, every key of the pipeline (``depends_on`` may only grow) and
every function and import of its modules must come back unchanged, nothing the
draft adds may bind or change a name the module already has (a second ``def`` or an
assignment of the same name would replace the original when the module is imported),
and at least one node must be new. What it finds goes back to the model like a
validation error; the code it adds is held to the review's rules (no I/O of its
own, no ``collect()``, no credential, no commands, network calls or file deletions;
``import os as o`` and ``from os import system`` are followed). The code a ``new``
draft or a ``fix`` adds is held to the same review; a line a file already had is not the
draft's, so a fix is not asked to take out what was there.
That review is a net for the obvious, **not a sandbox**: it reads the code, it does
not confine it. Code a model wrote runs with the pipeline's own access once it is
applied, so read the diff before you apply it. The pipeline file in the draft is
Ducta's: the new nodes are added to it as it is, comments and layout kept, so
the diff shows only what is new. ``apply`` asks again — even with ``--force``.
Problems the pipeline already had do not block an extension; only those it adds
do. Like a fix, a file holding a credential is never sent to a remote model.

Fix a pipeline
--------------

``ducta ai fix`` drafts a fix for an existing pipeline: its validation problems,
the error a run failed with, or what you say is wrong. A fix may rewrite that
pipeline's file, the modules its nodes run (a stream transform's ``module``
too), its nodes' files in ``quality/pipelines/``, and the catalog entries of the
datasets the pipeline writes — never an entry it only reads, nor anything else.
It is reviewed and applied like any draft. A fix or an extension of a streaming,
hybrid or ML pipeline is told that type's format (stream nodes and transforms;
``ml_stage``, ``split`` and ``ml_context``).

.. code-block:: bash

   ducta ai fix silver.clean                                  # its validation problems
   ducta ai fix silver.clean --error-file failure.log         # a run's traceback
   ducta ai fix silver.clean --note "Tuition comes in cents"  # what you know
   ducta ai drafts                                            # every draft, newest first

A draft is judged against the project as it was: problems it already had
elsewhere do not block a draft, and a fix is good only when no error is left on
its pipeline. A warning the draft adds that is usually a mistake — a dataset no
node writes, a required parameter no input fills — goes back to the model once;
the draft is kept either way, with the warning shown. A fix is checked without
running anything — run the pipeline in ``dev`` to confirm it.

When ``ducta check`` finds errors and a model is set up (and the project's
``ai:`` block allows it), it ends with the command that drafts the fix:
``Draft a fix with AI: ducta ai fix <pipeline>``.

Ask for changes
---------------

A draft that is almost right does not need to start over. ``revise`` sends the
model its own answer and what to change, and makes a new draft linked to the
first:

.. code-block:: bash

   ducta ai revise 20261010-172522 --note "group by school and year"

Propose a node's quality checks
-------------------------------

.. code-block:: bash

   ducta ai quality etl transform                    # the node's output, measured in dev
   ducta ai quality etl transform --note "order_id is the key" --env staging

Ducta reads the node's output in ``--env`` (up to 50,000 rows), measures it —
for each column its type, share of nulls, number of distinct values and, for
numbers, the minimum and maximum — and sends those figures, never a row or a
value of a text column. The model proposes the node's whole ``quality`` block
using the checks Ducta can prove (``schema``, ``row_count``, ``empty_dataset``,
``null_rate``, ``duplicates``, ``range``) and a gate. **Ducta then runs that
block on the data it measured**: a check that would fail today goes back to the
model with the reason, so the draft you review passes on the current data.

The model writes no file: Ducta puts the block where the node's checks live —
under the node in the pipeline file, or in the ``quality/pipelines/`` file that
holds them (a node with no checks yet goes to its pipeline's quality file when it
has one) — keeping its comments and layout. When the output has not been written in
that environment yet, the draft says it was not checked against data — run the
pipeline first.

Document the project
--------------------

.. code-block:: bash

   ducta ai document

Proposes a one-line ``description`` for every dataset, pipeline and node that
has none, and lists in ``metadata.pii`` the columns that hold personal data
(names, emails, phones, addresses, ids). Only what is missing is added — an
existing description is never replaced, and no other key changes. Column names
come from a dataset's ``schema``, or the header of its local data in ``--env``.

Explain a failed run
--------------------

.. code-block:: bash

   ducta ai explain --error-file failure.log
   ducta start --pipeline etl --env dev 2>&1 | ducta ai explain --error-file -

Ducta diagnoses the error first — the kind of failure, the line of your code it
was raised on, or, when the error gives no line (a Spark error), the function
of the node that failed — and the model explains it in three parts: *what
happened*, *why*, *what to do*. Nothing is changed. In the web app, a failed
run's page has **Explain with AI**: it also knows what changed since the last
good run, and the explanation is kept with the run
(``.ducta/ai/explanations/``), so reading it again costs nothing.

Review a node
-------------

.. code-block:: bash

   ducta ai review etl load                     # Ducta's checks, then the model's view
   ducta ai review etl load --no-ai             # only Ducta's checks: no model, no data sent
   ducta ai review etl load --fail-on high      # exit 3 when something high is found (CI)

Two passes, both checked by Ducta. First what Ducta is sure of, without a
model: a retried node whose output is appended (a retry duplicates rows), runs
that come within 20% of the node's timeout (from the run certificates),
``collect()``/``toPandas()`` or row-by-row loops, files read or written inside
the function, a credential in the code, ``requires_dates`` the function cannot
receive, an output other nodes read with no checks, and the validator's
problems. Then the model reads the node's function (numbered), its effective
settings in ``--env``, how long its last runs took and those findings, and
adds what it sees. **Each of its findings must cite a line of the function —
quoting it as it is — or a setting the node has**; one that does not is
dropped, and the review says how many were. Findings already made by Ducta are
not repeated.

A review changes nothing; it is kept per node (``.ducta/ai/reviews/``). To act
on a finding, draft a fix: ``ducta ai fix PIPELINE --note "<the finding>"``.

Review a pipeline
-----------------

.. code-block:: bash

   ducta ai review silver.sales                 # the whole pipeline: every node, and across them
   ducta ai review silver.sales --no-ai         # only Ducta's checks

Without a node, the review covers the whole pipeline. Ducta's checks run for
every node (each finding names its node) plus the pipeline's own: no
``metadata.owner``, the pipeline or its nodes without a description, nothing in
it checking its data. The model then sees the pipeline's file and every node's
function (numbered) and may add findings — **each names its node and must cite
a line of that node's function, or a setting**; one about a node the pipeline
does not have, or a line that does not match, is dropped. It may also suggest up
to three **ideas for new nodes**: those are not checked, and each is a request
for ``ducta ai extend``. A pipeline too large for the model's window is refused
before anything is sent (review its nodes one by one). The review is kept per
pipeline (``.ducta/ai/reviews/pipelines/``) and changes nothing.

Ducta Architect: design and build several pipelines
---------------------------------------------------

For more than one pipeline, Architect designs first and builds after. The model
writes a **blueprint** — new datasets (keys, write mode, columns, contract, PII),
new pipelines and nodes, and each node's logic in words — and Ducta checks it
without a model: names that are taken, inputs that exist, one writer per
dataset, data flowing bronze → silver → gold, ``merge`` only on Delta with keys,
sources that are declared. Then Ducta writes every YAML file itself (a quality
block per output from its contract) and the model writes only each pipeline's
module, accepted only with exactly the functions and parameters the blueprint
implies and without I/O of its own:

.. code-block:: bash

   ducta ai architect plan "revenue per store and day"   # a blueprint draft
   ducta ai revise <draft> --note "keep refunds out"      # ask for changes
   ducta ai architect build <draft>                       # one draft with every file
   ducta ai apply <built-draft>
   ducta ai architect verify silver.stores gold.stores --run --tests   # dev only

When the request leaves something open (which source, what identifies a row),
the model asks first: ``plan`` prints its questions; answer them with ``--note``.
Without a model, ``ducta ai architect check <file>`` judges a blueprint written
by hand (or by another assistant) and ``ducta ai architect scaffold <file>`` makes
it a draft whose functions are stubs to fill in. A blueprint draft is never
applied; ``verify`` never runs in a protected environment.

Ducta Sentinel: incidents and safe re-runs
------------------------------------------

Sentinel watches a project's runs once the project turns it on:

.. code-block:: yaml

   sentinel:
     enabled: true
     environments: [dev]        # where it may re-run — never a protected one
     retry_infra: {max_attempts: 2, backoff_seconds: [60, 300]}
     wait_for_upstream: {max_wait_minutes: 60}   # how long a run lacking upstream data waits
     rerun_stale: false         # re-run nodes whose code changed since their last success
     catch_up: false            # run a pipeline that is late for its SLA, instead of escalating
     max_actions_per_day: 10
     propose: {explain: true, fix_draft: true, remote: false}

A failed run opens an incident (one per pipeline, environment and kind, until a
successful run resolves it). Ducta diagnoses it and a fixed table — not the
model — chooses what to do: a transient infrastructure failure (not missing
credentials, a missing driver or a full disk) is re-run after a backoff when
every output it re-writes is overwritten or merged (never when one is appended:
rows would be written twice); a run that lacked its upstream's data waits for that
pipeline (at most ``wait_for_upstream.max_wait_minutes``, 60) and is re-run when it
succeeds; code, configuration and quality-gate
failures go to a person, with an explanation and a fix draft from the model when
one is configured — never applied. Unasked, only a **local** model proposes: a
remote one would receive the failing pipeline's code and the run's error without
anyone deciding to send them, so it takes ``propose: {remote: true}``. A re-run covers the failed nodes and every
node downstream of them, and is the same check for ``rerun_stale``. A re-run happens only if the policy allows it
at that moment (enabled, the environment listed and not protected, the pipeline
matching, not paused, budget left); otherwise the incident is escalated with the
reason. Late (``metadata.sla``) and unusually slow runs (more than 1.5 times the
pipeline's p95, once it has five runs) open incidents too — a run the server
started as well as one seen in a scan. A late pipeline is run now when ``catch_up``
is on, and escalated otherwise. An alert rule with ``when: [sentinel]``
hears about escalations and recoveries.

It runs inside the server (each finished run at once, and a pass every
``SENTINEL_SCAN_MINUTES`` minutes when ``DUCTA_WORKSPACE`` is set) and as a daemon:

.. code-block:: bash

   ducta ai sentinel watch --env dev           # a pass every 60 s; --once for cron
   ducta ai sentinel status
   ducta ai sentinel incidents                 # --output-format json
   ducta ai sentinel triage <run-id>           # what it would do, without acting
   ducta ai sentinel pause --reason "db maintenance"   # and: resume
   ducta ai sentinel resolve <incident> --note "fixed upstream"

Its state and an audit log of every action are in ``.ducta/ai/sentinel/``.
Incidents resolved or ignored more than 90 days ago move to
``incidents/archive/``: they leave the lists, and stay readable by id. A
run is triaged once: Sentinel keeps a mark of the newest run it has seen per
environment, however long the history. Its lock covers deciding, never a re-run
or a model call, so a re-run in progress does not hold up the triage of other
runs; ``watch`` stops a re-run after ``--rerun-timeout`` seconds (4 hours).

A person may resolve, ignore or re-run an incident (``sentinel.manage``; the
re-run is that person's run) and ask the model for a proposal — an AI job,
``{"kind": "sentinel_propose", "incident_id": …}``, which needs ``ai.use``.

Agents for your assistant
~~~~~~~~~~~~~~~~~~~~~~~~~

``ducta skill install --agents`` also installs both as Claude Code agent
definitions (``.claude/agents/ducta-architect.md``, ``ducta-sentinel.md``). They
lean on the commands that need no model (``architect check``/``scaffold``,
``sentinel triage``/``incidents --output-format json``), so the assistant brings
the reasoning and Ducta the rules. ``ducta-sentinel`` reads and never edits.

In the UI
---------

* **Build with AI**, next to *New pipeline* on a project's pipelines, opens the
  dialog: describe the pipeline, watch each attempt (*Stop* ends it, *Run in
  background* closes the dialog and says when it is done), review the files and
  their diff, then *Apply*, *Ask for changes…* or *Discard* (which asks first).
  *Drafts (n)* lists the earlier ones.
* **Several pipelines — design first**, the second choice in *Build with AI*, is
  Ducta Architect: the model may ask a few questions first; the blueprint is
  shown as a map of datasets per layer (what it reuses, what it adds, how each is
  written and its contract) beside what Ducta's checks found and the model's
  assumptions (*Ask for changes* or *Build*); the build shows each module and how
  it was accepted, then the usual review and *Apply*.
* **Fix with AI** appears above the problems of a pipeline that has errors, and
  on a failed run (which sends its error along).
* **Explain with AI**, on a failed run, shows the explanation under the run's
  diagnosis; it is kept with the run (↻ asks again).
* **Propose with AI**, on a node's *Quality* tab, proposes its checks — measured
  in the environment you pick — through the same draft dialog.
* **Document with AI**, next to *Build with AI*, appears while some dataset,
  pipeline or node has no description.
* **Review pipeline** and **Add nodes with AI**, at the top of a pipeline: the
  review opens in a drawer — the pipeline's findings, then each node's (*Draft a
  fix*, *Propose checks*, *Open its review*), and the ideas for new nodes, each
  with *Add this node*; adding nodes opens the draft dialog, whose review shows
  what is added and what Ducta checked. A pipeline built with AI opens with its
  review.
* **Review**, a tab of a node's inspector, shows its last review: *Run checks*
  (Ducta's, at once, no model) or *Review with AI*. Each finding links to its
  line and has *Draft a fix*, which opens a fix draft with the finding as its
  note.
* **Runs → Reliability** is Ducta Sentinel's page: where it acts, the day's
  re-runs, what it is handling and what needs a person, and each incident with
  its explanation, the fix it drafted (*Review the fix* opens the usual draft
  review — never applied from there), its timeline, and *Mark resolved*,
  *Ignore* or *Re-run* (never in a protected environment). A failed run says what
  Sentinel does about it, with a link to the incident.
* **Settings → AI** chooses the server's provider and model, tests the
  connection and keeps an API key in the server's keychain. Everyone with
  ``ai.use`` sees it; only an admin (``ai.configure``) changes it.

Applying writes the files and opens the pipeline; it never commits or runs it.

From the API
------------

The UI uses the same builder through the server (see :doc:`server_api`):

.. list-table::
   :widths: 45 55
   :header-rows: 1

   * - Route
     - Does
   * - ``GET /api/ai/settings``
     - Provider, model, endpoint, whether it is local, and where the key comes
       from (masked). Needs ``ai.use``.
   * - ``PUT /api/ai/settings``
     - Choose the server's provider and model (``ai.configure``). Fields left
       out keep their value; ``null`` resets one. ``api_key_env`` may only be
       the provider's own variable or a ``DUCTA_AI_*`` one, and another
       endpoint for ``openai``/``anthropic`` needs its own key.
   * - ``PUT`` / ``DELETE /api/ai/key``
     - Keep or remove an API key in the server's keychain (``ai.configure``).
       The key is never returned.
   * - ``GET /api/ai/models``
     - What the configured provider serves; also a connection test.
   * - ``POST /api/ai/models/test``
     - The same for settings not saved yet (the body of ``PUT /api/ai/settings``;
       ``ai.configure``, since it reaches the endpoint given). Saves nothing.
   * - ``POST /api/projects/{id}/ai/jobs``
     - Start a draft: ``{"request": "..."}``; ``{"kind": "fix", "pipeline":
       "...", "note": "...", "execution_id": "..."}`` to fix a pipeline from a
       failed run; ``{"kind": "revise", "draft_id": "...", "note": "..."}`` to
       ask for changes; ``{"kind": "quality", "pipeline": "...", "node": "...",
       "env": "dev"}`` for a node's checks; ``{"kind": "extend", "pipeline":
       "...", "request": "..."}`` to add nodes to a pipeline; ``{"kind": "docs"}`` for the
       descriptions; ``{"kind": "explain", "execution_id": "..."}`` to explain a
       failed run (the job then holds ``explanation``, and no draft). Answers
       ``202`` at once.
   * - ``POST /api/projects/{id}/ai/reviews/{pipeline}/checks``
     - Ducta's own checks of a whole pipeline, at once and without a model.
   * - ``GET /api/projects/{id}/ai/reviews/{pipeline}``
     - The pipeline's last review, or ``404``. With the model, a job:
       ``{"kind": "review_pipeline", "pipeline": "...", "env": "dev"}`` (the job
       then holds ``review``, with ``ideas``).
   * - ``POST /api/projects/{id}/ai/reviews/{pipeline}/{node}/checks``
     - Ducta's own checks of a node, at once and without a model.
   * - ``GET /api/projects/{id}/ai/reviews/{pipeline}/{node}``
     - The node's last review, or ``404``. A review with the model is a job:
       ``{"kind": "review", "pipeline": "...", "node": "...", "env": "dev"}``
       (the job then holds ``review``).
   * - ``GET /api/projects/{id}/ai/explanations/{execution_id}``
     - The kept explanation of a run, or ``404`` (``ai.use`` and
       ``execution.read``).
   * - ``GET /api/projects/{id}/ai/jobs/{job}``
     - Its attempts so far; ``draft_id`` once done. Seen by who started it
       and by admins. Jobs are kept in ``.ducta/ai/jobs/``, so any server
       worker answers.
   * - ``DELETE /api/projects/{id}/ai/jobs/{job}``
     - Stop it: it reads as ``cancelled`` at once, makes no further request
       to the model and saves no draft.
   * - ``GET /api/projects/{id}/ai/drafts[/{draft}]``
     - The drafts; one with its files, diff, problems and attempts.
   * - ``POST /api/projects/{id}/ai/drafts/{draft}/apply``
     - Write it (``pipeline.write``). ``409`` if a file changed since;
       ``400`` if it does not validate now, unless ``{"force": true}``.
   * - ``DELETE /api/projects/{id}/ai/drafts/{draft}``
     - Discard it.

On a server without a keychain (a Linux container, typically), set the
provider's variable — ``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY`` — in the
server's environment instead.

What the model sees
-------------------

The configuration a reviewer would see in a pull request: dataset names,
formats, descriptions and declared schemas; pipelines and their nodes; the
*names* of ingestion sources; the signatures of the project's functions; one
existing pipeline file and one node function as examples of house style, with
any credential written in them (a password or key, quoted or not, one inside a
connection string such as ``jdbc:…;password=…``, a URL's password, a bearer token,
a private key, a JWT) masked. A credential written in a setting — an ingest
node's ``options``, ``spark_config``, a node's settings in a review — is sent as
``***`` (``${VAR}`` placeholders go as they are).

Never data rows, connection settings, catalog paths or ``.env``. A fix also
sends the files it may change and, when given, the run's error — with a URL's
password, ``password=``/``token=``-style values and bearer tokens replaced by
``***``; the rest of the error goes as it is. The files a fix may change go
whole, since the model answers with whole files: one that holds a credential is
not sent to a remote provider at all (move the value to a variable, or use a
local model; a password with spaces in it is the one shape not recognised), and a pipeline whose files exceed 60,000 characters is refused.
``ducta ai revise`` checks those files again against the provider it sends them
to. With Ollama, a request too large for ``context_tokens`` is refused before it
is sent.
With a remote provider, ``ducta ai new``, ``fix`` and the UI say where this —
configuration and code — is being sent before they send it.

What a project allows: the ``ai:`` block
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Which model answers is the machine's choice (``~/.ducta/ai.toml``); whether a
project may be sent to one is the project's, in ``ducta.yaml`` (or the
``[ai]`` table of ``ducta.toml``, the ``"ai"`` key of ``ducta.json``):

.. code-block:: yaml

   ai:
     enabled: true    # false: no AI feature runs on this project
     remote: false    # only a local model (Ollama, LM Studio, a server on this machine)

Both default to ``true``. Every feature checks the block before its first
request — drafts, fixes, extensions, proposals, Architect, reviews,
explanations and Sentinel's proposals — and refuses with a message that names
the key (HTTP ``403`` from the API). Only this block is read, so it holds for a
project that does not validate too; a block that cannot be read allows nothing.
It is the same in every environment. Sentinel's own ``sentinel.propose.remote``
still decides whether Sentinel proposes *on its own* with a remote model.

Measure a model: ``ducta ai eval``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: bash

   ducta ai eval                                  # every case, once
   ducta ai eval --repeat 3                       # every case three times
   ducta ai eval --case fix-wrong-dataset --case new-spanish
   ducta ai eval --list                           # the kept reports
   ducta ai eval --compare 20261024T101500Z-qwen2.5-coder-14b   # with its previous one
   ducta ai eval --out qwen14b.json --output-format json  # also a copy, as JSON

Runs fixed cases — three intents drafted from a request (one asked in Spanish),
fixes of a broken pipeline (a stream setting in the wrong block and a misspelt
check in a quality file among them), new nodes for an existing pipeline
(``extend``, batch and stream), a draft revised with a note, an Architect
blueprint, intents compiled to code (batch, streaming and ML features), a pipeline review and an explanation of a
failed run — each on a fresh copy of the ``medallion_basic`` (or
``streaming_basic``) template in a temporary folder, with the configured model. A case passes on
Ducta's checks alone: the draft validates and reads what the case asks for (an
extension adds a node and changes none of the others), the review or
explanation came back readable and complete. A run the model never answered
(unreachable, timed out, rate-limited) is not a failure: the case is marked
*no answer* and left out of the pass rate, which counts only the cases the
model answered. When Architect asks questions before designing, the case
answers them once ("use your best judgement"), as a person would in the web
app; asking again fails it. The report gives the pass rate,
attempts per draft, time, tokens and the ``prompt_version`` of each result, so
two models, or two versions of Ducta's prompts, can be compared. Nothing of
yours is read or changed; with a remote model the template projects are sent to
it, so the command asks first (``--yes`` to skip).

A model does not answer the same way twice. With ``--repeat N`` (1–10) every
case runs N times, each on its own copy: it passes only when every run does
(``2/3`` when one did not), and a case that passes some runs and fails others is
reported as *flaky*.

Every report is kept in ``~/.ducta/ai/evals/`` (``$DUCTA_HOME``; the last 50),
named by when it ran and the model. After a run, the command compares it with
the same model's previous report: which cases it gained or lost, and the change
in pass rate, attempts, tokens and time — a case whose prompt changed in between
says so. ``--list`` and ``--compare A [B]`` (ids from ``--list``, or files
written with ``--out``) read the reports without asking any model.

The web app's server can measure its own model too, for admins
(``ai.configure``): ``POST /api/ai/evals`` with ``{"cases": [...], "repeat": 3,
"confirm_remote": true}`` starts a job (``confirm_remote`` is required with a
remote model; without it the answer is ``409`` and says what would be sent),
``GET /api/ai/evals/jobs/{id}`` shows each case as it ends and ``DELETE`` stops
it, and ``GET /api/ai/evals``, ``/api/ai/evals/{id}`` and
``/api/ai/evals/compare?a=…&b=…`` read the same reports as the CLI. The
evaluation reads no project, so a project's ``ai:`` block does not apply to it.

In the web app this is **Settings › AI › Measure this model**, shown to admins
only: tick the cases, choose 1, 3 or 5 runs per case and run it (with a remote
model, a dialog says what is sent where and asks first). Each case shows up as it
ends, with its first reason for failing; Stop ends it and keeps nothing. The
report gives the pass rate, flaky cases, attempts per draft, time and tokens,
what was gained or lost since the same model's previous report, and a row per
case; *Download JSON* saves it. Every kept report — the CLI's too, marked CLI or
server — is listed below, and *Open* shows it.

Tokens and retries
~~~~~~~~~~~~~~~~~~

``ducta ai new``, ``fix``, ``review``, ``explain`` and ``eval`` end with the
tokens the model took (``Model usage: 12,345 tokens in (8,000 cached) · 2,345
out``); drafts, reviews and explanations keep them (``usage``) with the
``prompt_version`` that made them, and the API returns both; the web app shows
the same words on a draft, a review and an explanation. A hosted
OpenAI-compatible endpoint that answers ``429`` (rate limited) or ``500``/
``502``/``503``/``504``/``529`` is asked again up to twice, after its
``Retry-After`` (up to 60 s) or 2 s and then 4 s; Claude's SDK retries on its
own. A review or an explanation whose answer cannot be read, or was cut off
by the output limit, is asked once more.

Choosing a local model
~~~~~~~~~~~~~~~~~~~~~~

Writing YAML that validates and code that matches it needs a code model of
about 7B parameters or more (for example ``qwen2.5-coder:7b`` or ``:14b``). A
small general model such as ``llama3.2`` (3B) usually exhausts its attempts:
the draft is saved with its problems, but it will not validate. Without
``--model``, ``ducta ai setup`` picks the largest code model the server has, and
says so when it has none.

Where the code goes
~~~~~~~~~~~~~~~~~~~

New modules go where the project already keeps the code its nodes run: the
folder most ``run:`` references use — ``pipelines/`` in the projects
``ducta template`` creates, ``src/`` in others (and when there is none yet).

Exit codes
~~~~~~~~~~

``ducta ai`` exits ``0`` when it worked, ``2`` when the configuration or the
request is wrong (no provider, no key, no project), ``3`` when a draft does not
validate, and ``5`` when the model could not be reached or understood.
