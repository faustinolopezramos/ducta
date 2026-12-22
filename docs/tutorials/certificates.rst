Run Certificates
=================

Every pipeline run that terminates — success or failure — writes a
**Run Certificate**: a self-hashed, optionally signed JSON record of what ran,
against which data, with what result. This tutorial covers what a certificate
actually proves, how to configure and inspect one, and the mistakes that make
a certificate say less than it looks like it says.

Where it lives
---------------

.. code-block:: text

   <paths.output>/<environment>/.ducta/runs/<run_id>/certificate.json

One file per run, under the environment's output so a ``dev`` run and a ``prod``
run with the same pipeline never collide (``settings.run_certificate_dir``
moves it).

Anatomy of a certificate
-------------------------

A trimmed real certificate, from a batch ingestion run:

.. code-block:: json

   {
     "schema_version": "1.12",
     "run_id": "f9fb815596a74bf2a66d6cf3570b5493",
     "pipeline": "bronze.ingestion",
     "environment_name": "base",
     "status": "success",
     "started_by": { "via": "cli", "user": "ana" },
     "config_fingerprint": "sha256:aa6f58fe...",
     "environment": {
       "python_version": "3.13.14",
       "git_commit": "b7f0e91",
       "git_dirty": false,
       "pip_packages": { "...": "..." }
     },
     "nodes": [
       { "name": "bronze.ingest_student", "type": "ingestion",
         "status": "success", "duration_seconds": 2.69,
         "outputs": ["bronze.education.student"] }
     ],
     "outputs": {
       "bronze.education.student": {
         "row_count": 395,
         "schema_hash": "b04ea2c3296853c6...",
         "engine": "spark",
         "algorithm": "xxhash64-multiset/v3",
         "mode": "exact",
         "content_hash": "9e1c07d2a4f3...",
         "fingerprint": "ad16e8e5da9e..."
       }
     },
     "quality": [
       { "node": "bronze.ingest_student", "phase": "sanity",
         "passed": true, "score": 1.0, "errors": 0, "warnings": 0 }
     ],
     "evidence_complete": true,
     "evidence_gaps": [],
     "certificate_hash": "sha256:3f9dfe0f...",
     "signature": "hmac-sha256:e89b7169...",
     "key_id": "614db60e"
   }

The fields that matter most when you're deciding how much to trust a given
certificate:

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Field
     - What it tells you
   * - ``config_fingerprint``
     - Hash over the five config documents (global config, pipelines,
       nodes, input, output). Changes the instant *any* of them changes —
       lets you confirm "this ran with the config I think it did" without
       diffing YAML by hand.
   * - ``inputs`` / ``outputs``
     - Per-dataset fingerprints: ``row_count``, ``schema_hash``,
       ``algorithm``, ``mode``, ``content_hash``. This is the part that
       actually proves something about the *data*, not just that a node ran.
   * - ``started_by``
     - Who started the run: ``{"via": "server", "user_id": ...}`` for a run the API
       server started (no ``user_id`` with auth off), ``{"via": "cli", "user": ...}``
       (the OS login) for one started from the command line. Covered by the hash
       and the signature like every other field; a CLI login is what the machine
       said, not an authenticated identity.
   * - ``mlops_run_id``
     - Only on ML pipelines: the id of the tracked run (``ducta experiment show``) this
       certificate attests. The run carries the certificate's ``run_id`` as its
       ``ducta_run_id`` tag, so each finds the other.
   * - ``evidence_complete`` / ``evidence_gaps``
     - ``False`` (plus a reason) when the run's ledger failed to record
       something it was asked to. The certificate still gets written — a
       partial record beats none — but it says so, instead of looking
       identical to a complete one.
   * - ``certificate_hash``
     - SHA-256 over every field above. Detects corruption.
   * - ``signature`` / ``key_id``
     - Present only when a signing key was configured. Turns "not
       corrupted" into "produced by whoever holds the key" — see below.

Three levels of proof — don't conflate them
---------------------------------------------

A certificate can back up three different claims, and they require
different things from you:

.. list-table::
   :header-rows: 1
   :widths: 20 35 45

   * - Level
     - What it proves
     - What it needs
   * - ``certificate_hash``
     - The file hasn't been corrupted or hand-edited since it was written
       (a truncated copy, a bad merge).
     - Nothing — always present, computed with no secret.
   * - ``signature``
     - The certificate was produced by someone holding the signing key —
       *attribution*, and what makes it tamper-**evident** rather than just
       tamper-detectable.
     - ``DUCTA_CERTIFICATE_KEY`` set at run time. Without it, anyone who
       edits the JSON can recompute ``certificate_hash`` themselves and
       ``verify`` still passes.
   * - ``--reproduce``
     - The pipeline is genuinely reproducible: run it again today and every
       output's fingerprint still matches what the certificate claims.
     - The pipeline still runnable against the same (or an equivalent)
       input, and a fingerprint ``algorithm`` that hasn't changed since the
       certificate was written (see *Comparing certificates* below).

The source is blunt about the first point, and it's worth repeating exactly:

    ``certificate_hash`` is a keyless SHA-256 over every other field... It is
    not by itself evidence against a motivated editor, who can recompute the
    hash over their own content and pass verification.

**If a certificate needs to hold up as evidence — an audit, a dispute, "prove
this ran the way we said it did" — set the signing key.** An unsigned
certificate is a checksum against accidents, not a claim you can defend
against someone who edited it on purpose.

A signed certificate records *that* it was signed inside the hashed content,
so deleting the signature to pass it off as merely unsigned does not work
either: ``verify`` rejects it with or without the key. Certificates written
before schema ``1.3`` carry no such marker, so ``verify`` cannot tell "never
signed" from "signature removed" for them: given a key, it reports them as
*unverifiable* rather than passing them. Verify them without a key to check
their integrity alone.

Signing with a public and a private key (Ed25519)
-------------------------------------------------

With ``DUCTA_CERTIFICATE_KEY`` one secret both signs and verifies, so whoever verifies
could also sign. With an Ed25519 key pair, an auditor verifies with the public key and
cannot forge a certificate. Install ``ducta[signing]`` and create the pair once:

.. code-block:: python

   import ducta

   private, public = ducta.generate_ed25519_pair()
   open("key.pem", "wb").write(private)       # keep it secret, outside the project
   open("key.pub.pem", "wb").write(public)    # hand it to whoever verifies

.. code-block:: bash

   export DUCTA_CERTIFICATE_PRIVATE_KEY=/secure/key.pem
   ducta start --env dev --pipeline etl
   ducta certify verify --run-id <id> --env dev --public-key key.pub.pem

``verify`` then reports ``[signature: valid (ed25519)]``.

Require the signature in CI
~~~~~~~~~~~~~~~~~~~~~~~~~~~

By default ``verify`` also passes (exit 0, with a warning) a certificate that has no
signature, or a signed one when no key is given: it then only checks that the content
matches its own hash. Someone who can edit the file can remove the signature, change
the content and recompute that hash. Where the exit code decides something, ask for
authentication:

.. code-block:: bash

   ducta certify verify --run-id <id> --env prod --require-signature

It exits 3 unless the signature was checked with a key
(``DUCTA_CERTIFICATE_KEY`` or ``--public-key``).

Configuring certification
---------------------------

In ``ducta.yaml``:

.. tab-set::
   :sync-group: ducta-format

   .. tab-item:: TOML
      :sync: toml

      .. code-block:: toml

         # ducta.toml
         version = 2
         project = "sales"

         [paths]
         input = "data"
         output = "data"

         [settings]
         evidence_level = "record"
         enable_data_fingerprinting = true
         fingerprint_mode = "auto"

         [environments.prod.settings]
         evidence_level = "signed"

   .. tab-item:: YAML
      :sync: yaml

      .. code-block:: yaml

         # ducta.yaml
         version: 2
         project: sales
         paths: {input: data, output: data}
         settings:
           evidence_level: record              # off | record (default) | required | signed
           enable_data_fingerprinting: true
           fingerprint_mode: auto              # auto (default) | exact | exact_crypto | sample | schema
         environments:
           prod:
             settings: {evidence_level: signed}

   .. tab-item:: JSON
      :sync: json

      .. code-block:: json

         {
           "version": 2,
           "project": "sales",
           "paths": {
             "input": "data",
             "output": "data"
           },
           "settings": {
             "evidence_level": "record",
             "enable_data_fingerprinting": true,
             "fingerprint_mode": "auto"
           },
           "environments": {
             "prod": {
               "settings": {
                 "evidence_level": "signed"
               }
             }
           }
         }

Certificates are written to ``<paths.output>/<env>/.ducta/runs/<run_id>/``
(``run_certificate_dir`` overrides it).

Signing key, as an environment variable (preferred over a config value —
see below):

.. code-block:: bash

   export DUCTA_CERTIFICATE_KEY="a-long-random-secret"

A key can also live at
``settings.certificate_signing_key``, but Ducta logs a warning if you
do — a key in a config file is usually committed to version control, and a
short, human-chosen value is brute-forceable from the certificate's public
``key_id``. Prefer the environment variable.

On the API server of ducta-server (``RUN_ISOLATION=process``, the default
once authentication is on), set the key in the server's environment. The run's
own process never gets it: the run writes its certificate unsigned and the
server signs it when that process ends, after checking that it is the
certificate of the run it started, unaltered. So a pipeline's code cannot sign
a certificate for a run that never happened. (A key in
``settings.certificate_signing_key`` is readable by that code, being in the
project.)

Fingerprint modes: what "exact" is buying you
------------------------------------------------

``fingerprint_mode`` controls how thoroughly each dataset is hashed, and the
difference is not cosmetic:

.. list-table::
   :header-rows: 1
   :widths: 15 35 50

   * - Mode
     - How it hashes
     - What it misses
   * - ``auto`` (default)
     - Cost proportional to what the run processed: a Delta input by its commit
       version (no scan), an input with an incremental window by every row of the
       window, any other input by every row up to ``fingerprint_exact_max_bytes``
       (10 GiB) and by a sample above it; outputs by every row of the batch written.
     - Whatever the strategy it picked misses — the certificate records the mode
       actually used (``exact``, ``delta``, ``sample``), and ``certify`` flags it.
   * - ``exact``
     - Order-independent digest over **every row** (Spark: ``xxhash64`` per
       row, aggregated by count/sum/bit_xor). A single changed cell
       anywhere — first row or last — changes the fingerprint. Insensitive
       to row reordering or repartitioning.
     - Nothing, short of a hash collision.
   * - ``exact_crypto``
     - The same over every row, with SHA-256 instead of ``xxhash64``.
     - Nothing; slower, for when a hash collision must be ruled out.
   * - ``sample``
     - ``fingerprint_sample_rows`` rows (default 100). Spark: the rows with the
       lowest row hash — chosen by content, so a reordering does not change the
       sample. pandas: head, middle and tail.
     - A change to any row outside the sample is invisible. On a large table
       this is most of it.
   * - ``schema``
     - Hashes column names and types, and counts the rows.
     - Every row's content. Two datasets with the same schema and row count
       and completely different content fingerprint identically.

The legacy aliases ``fast`` and ``full`` still parse — they map to
``sample`` and ``exact`` respectively — but write ``exact``/``sample``/
``schema`` explicitly in new configs. ``fast`` in particular reads like
"the quick version of exact" and is actually "hash a 100-row
sample"; a project that sets it without realizing what it maps to ends up
with certificates that look complete and aren't.

**``exact`` is for accidents, ``exact_crypto`` for adversaries.**
``xxhash64`` catches any *accidental* change — a bad merge, a partial reload, a
drifted upstream — at a cost you can afford on every run, but it is a fast,
non-cryptographic hash: someone who can already write the dataset could in
principle construct rows that land on the same digest with different content.
Where the certificate has to survive an adversary — the same place you want
the signing key — use ``exact_crypto``: same order-independence, same
distributed aggregation, no collecting rows to the driver; you pay a SHA-256
per row.

``sample``/``schema`` are legitimate choices when a full scan is too
expensive for a given project's data volume — that's a real trade-off, not
a mistake — but make it a deliberate one, and know that ``ducta certify
show`` and ``ducta certify verify`` both flag a non-``exact`` mode
explicitly for exactly this reason (see below).

The CLI, end to end
----------------------

.. code-block:: bash

   ducta certify list  [--env base] [--dir <runs-dir>]
   ducta certify show    --run-id <id-or-prefix> [--json]
   ducta certify verify  --run-id <id-or-prefix> [--reproduce] [--start-date ...] [--end-date ...]
   ducta certify diff    <run_a> <run_b>

``--run-id`` accepts a unique prefix — you don't need to paste the full
UUID.

``list`` — every run recorded here
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: text

   $ ducta certify list --env base

    Run ID        Pipeline    Status      Env    Started   Duration  Quality     Signed
    ────────────────────────────────────────────────────────────────────────────────────
    f9fb815596a7  bronze.ing  ✓ success   base   3h ago    2.9s      2/2 passed  🔏

*Quality* counts the run's checks. A stream run checks each micro-batch instead, so
it shows how many checked batches passed (``4/4 batches passed``, or ``3/4 batches
passed (1 blocked)``), summed over its nodes.

``show`` — inspect one run
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: text

   $ ducta certify show --run-id f9fb8155

   ╭─────────────────────────── Run Certificate ───────────────────────────╮
   │ Run ID              f9fb815596a74bf2a66d6cf3570b5493                  │
   │ Pipeline            bronze.ingestion                                  │
   │ Status              ✓ success                                        │
   │ Signed              🔏 yes (key 614db60e)                             │
   ╰─────────────────────────────────────────────────────────────────────╯
                                    Datasets
    Key                          I/O      Rows   Schema hash        Fingerprint
    ─────────────────────────────────────────────────────────────────────────
    bronze.education.student     output   395    b04ea2c3296853c6…  exact

The ``Fingerprint`` column and the ``Signed``/``Evidence`` rows in the
summary panel are visible without ``--json`` — that matters. A
``sample``-mode fingerprint or an unsigned certificate used to be
indistinguishable from an ``exact``, fully attested one unless you passed
``--json`` and read the raw fields yourself. Now the pretty view says so
directly: a non-``exact`` mode prints in yellow (e.g. ``sample (100
rows)``), and an unsigned certificate reads *"no — hash only, not
tamper-evident"* rather than a bare *"no"*.

``verify`` — the tamper check
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: text

   $ ducta certify verify --run-id f9fb8155
   ✓ Certificate f9fb815596a7... verified (authenticated): hash matches and signature valid — untampered [signature: valid]

Without the key, a signed certificate verifies only its integrity, and says so:

.. code-block:: text

   ✓ Certificate f9fb815596a7... verified (integrity): integrity OK — signed, but the signature was NOT checked (no key provided); provide the key to rule out deliberate tampering [signature: present (no key)]

If any input or output was fingerprinted in ``sample`` or ``schema`` mode,
``verify`` also warns explicitly — this is the command people run
specifically to decide whether to trust a certificate, so the warning
belongs here, not only in the JSON:

.. code-block:: text

   $ ducta certify verify --run-id 19a88fcb
   ✓ Certificate 19a88fcb7fac... verified (authenticated): hash matches and signature valid — untampered [signature: valid]
   ⚠ fingerprint mode is not 'exact' for: bronze.education.student (sample) —
     a change outside what was hashed would not be detected

``verify --reproduce`` — the strong claim
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Re-runs the pipeline for real and compares every recorded output's
fingerprint against a fresh one:

.. code-block:: bash

   ducta certify verify --run-id f9fb8155 --reproduce

The reproduction never touches the real datasets: it writes them under
``<paths.output>/<env>/.ducta/reproduce/<run_id>/`` (emptied first), and its
nodes read what it wrote there. Its own certificate sits with the others and
says ``reproduction_of: <run_id>``, so ``certify diff`` can compare the two.

It runs over the dates the original run used: since certificate schema 1.9 the
certificate records them as ``run_window``. ``--start-date``/``--end-date``
override them (with a warning when they differ — other dates will most likely
not reproduce the outputs); a certificate written before 1.9 has no window, so
give the dates yourself. A Delta input is read at the version the original run
read; a Delta dataset the pipeline produces is read as the reproduction wrote it.
The web's **Reproduce** button behaves the same way.

Two outcomes beyond plain match/mismatch are worth knowing:

* If the original run was blocked by a quality gate, ``--reproduce`` says so
  and stops — comparing against outputs that were never written would be
  comparing against nothing.
* If the certificate was written by a different fingerprint algorithm (most
  often: before a Ducta upgrade), the comparison reports **not comparable**
  for that dataset rather than claiming the data changed. See the next
  section for why that distinction is deliberate.

``diff`` — compare two runs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: bash

   ducta certify diff <run_a> <run_b>

Compares config fingerprint, pipeline/environment/status, every output's
fingerprint, and every quality verdict. A real example — diffing a run
written with ``fingerprint_mode: sample`` against one of the same pipeline
written with ``fingerprint_mode: exact``:

.. code-block:: text

   $ ducta certify diff 19a88fcb7fac f9fb815596a7

     bronze.education.student   not comparable
       (algorithm differs: spark-minhash/v4 vs xxhash64-multiset/v3)

   ⚠ Certificates differ — see mismatches above

This is not a false alarm about the data — it's Ducta refusing to guess.
Two fingerprints only mean something relative to the algorithm that
produced them, so comparing across an algorithm change reports **"we
cannot tell"**, a genuinely different answer from **"the data changed"**.
Reporting the latter when only the measurement changed would be a false
alarm on every certificate written before a Ducta upgrade — exactly the
kind of noise that teaches people to stop reading the one signal this
system exists to give them.

Programmatic use
--------------------

Everything above is also a public, stable API:

.. code-block:: python

   from pathlib import Path
   from ducta import verify_certificate, load_certificate, build_certificate

   cert = load_certificate(Path("data/base/.ducta/runs/f9fb8155.../certificate.json"))
   result = verify_certificate(Path("...certificate.json"), signing_key=key)
   print(result.ok, result.reason, result.signature)

Useful for CI: verify (and optionally ``--reproduce``, via the CLI) every
certificate a pipeline run produces before promoting an artifact, without
writing custom parsing against the JSON schema yourself.

Checklist before you rely on a certificate
----------------------------------------------

- **Signing key set?** Check the ``Signed`` row in ``certify show``, or run
  ``certify verify`` and read the ``[signature: ...]`` suffix. ``present (no
  key)`` means the certificate is signed but *you* have no way to check it
  right now — get the key before treating it as verified. In a script, use
  ``--require-signature`` instead of reading the output.
- **Fingerprint mode?** ``certify show`` and ``certify verify`` both flag
  anything other than ``exact`` now. Know why a project chose ``sample`` or
  ``schema`` before trusting the certificate's data claim at face value.
- **``evidence_complete``?** If ``false``, read ``evidence_gaps`` — the
  certificate is telling you it couldn't record something, not hiding it.
- **Comparing two certificates?** Use ``certify diff``, not a manual JSON
  diff — it already knows when two fingerprints aren't comparable and won't
  report a false "changed."

See also
------------

- :doc:`mlops` — experiment tracking and the model registry. A node that
  scores with a registered model records it in the certificate
  (``nodes[].ml.model``: name, version, artifact hash), and ``certify diff``
  compares it.
- `core/README.md <https://github.com/faustinolopezramos/ducta/blob/main/src/ducta/core/README.md>`_
  — the certificate module in the context of the execution engine as a
  whole.
