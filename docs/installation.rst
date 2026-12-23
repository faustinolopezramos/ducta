Installation
============

Ducta is designed to be lightweight and modular: the engine and its command line,
with optional extras.

.. code-block:: bash

   pip install "ducta[spark]"      # then: ducta start, ducta check, ducta config validate…

Ducta is the engine, and works on its own. The web app and the AI tools are a separate
package, **ducta-server**, which runs its pipelines with Ducta; Ducta never needs it.
The extras below (Spark, MLOps…) are the engine's.

Requirements
------------

* **Python**: 3.11, 3.12, 3.13, 3.14 or 3.15
* **Spark**: 3.5 or 4.2 (``ducta[spark]`` installs 4.2). Python 3.14 needs Spark 4.
* **pandas**: 2, and 3 on Python 3.15 (pandas 2 has no build for it)
* **Java**: a JDK 17 or 21 for the ``spark`` extra (Spark 4 does not start on older
  ones; Spark 3.5 runs Arrow only on 17)
* **Package Manager**: ``pip``, ``conda``, or ``poetry``
* **OS**: Linux, macOS, or Windows

``ducta check`` (and the start of a local Spark session) warns about combinations known
not to work — Spark 3.5 on Python 3.14, Spark 4 on Java 11, pandas 3 before Python 3.15,
pandas 2 on 3.15 — with the fix.

On pandas 3 a missing text value is ``NaN``, and Spark's row-by-row conversion writes it
as the text ``"nan"``. Ducta's own conversions (a pandas node's result, a pickle
dataset, a write) turn it into null first. A node that calls ``spark.createDataFrame``
on a pandas frame itself should do the same:
``frame.astype(object).where(frame.notna(), None)``, or return the pandas frame and let
Ducta convert it.

To stay on Spark 3.5, pin it: ``pip install "ducta[spark,delta]" "pyspark>=3.5,<3.6"``
(pip then picks the Delta release for 3.5).

Two Spark defaults change results, and Ducta leaves both to the project. It warns
while ``settings.spark_config`` does not set them, to either value:

* **ANSI mode** (``spark.sql.ansi.enabled``), on by default in Spark 4: an invalid
  ``CAST``, a division by zero or an overflow stops the run, where Spark 3.5 returned
  ``NULL`` (or, for an overflow, a wrapped-around number). ``"false"`` keeps the Spark 3.5
  behaviour; ``"true"`` keeps the error.
* **The session time zone** (``spark.sql.session.timeZone``), by default the machine's:
  the same pipeline can compute other dates, timestamps and date partitions on a laptop
  and on a server. Set it, for example to ``UTC``; the projects ``ducta init project``
  creates set ``UTC``.

.. code-block:: yaml

   settings:
     spark_config:
       spark.sql.ansi.enabled: "true"
       spark.sql.session.timeZone: UTC

Standard Installation
---------------------

Install Ducta with the Spark extra, which pipelines run on:

.. code-block:: bash

   pip install "ducta[spark]"

``pip install ducta`` alone installs the core: ``ducta init``, ``ducta config``
and ``ducta certify`` work, but running a pipeline needs ``spark``.

Verified Installation
~~~~~~~~~~~~~~~~~~~~~

After installation, verify that the CLI is correctly mapped to your path:

.. code-block:: bash

   ducta --version

Modular Extras
--------------

Ducta follows a "pay-for-what-you-use" approach with its dependencies. You can install extra features as needed:

.. list-table::
   :widths: 25 75
   :header-rows: 1

   * - Extra
     - Description
   * - ``ducta[spark]``
     - PySpark and PyArrow: the engine pipelines run on.
   * - ``ducta[local]``
     - PyArrow: Parquet on the pandas engine (``settings.engine: pandas``), a
       pipeline with no JVM.
   * - ``ducta[excel]``
     - python-calamine: reading Excel files (``.xlsx``, ``.xls``) on the pandas engine.
   * - ``ducta[steps]``
     - DuckDB: :ref:`declarative steps <declarative-steps>` on pandas frames.
   * - ``ducta[ingest]``
     - SQLAlchemy and psycopg2: ``kind: ingest`` from PostgreSQL on the pandas engine.
   * - ``ducta[mysql]``, ``ducta[sqlserver]``, ``ducta[databricks-sql]``
     - The reader plus that database's driver.
   * - ``ducta[signing]``
     - cryptography: Ed25519 certificate signatures.
   * - ``ducta[delta]``
     - Delta Lake for local Spark (``delta-spark``): Delta reads, writes and ``merge``.
   * - ``ducta[mlops]``
     - MLflow, scikit-learn, NumPy, SciPy and Optuna: tracking, the model
       registry and hyperparameter search.
   * - ``ducta[boost]``
     - XGBoost. LightGBM models work too, but no extra installs it while it has no
       release without CVE-2026-92786: ``pip install lightgbm`` if you accept that,
       and load only models you trust. On macOS both need the OpenMP runtime, which
       pip cannot install: ``brew install libomp`` (without it ``import xgboost``
       fails with ``Library not loaded: @rpath/libomp.dylib``). scikit-learn
       bundles a libomp of its own: a process that trains with both (with
       several threads, sklearn first) has been seen to crash on macOS with a
       segmentation fault; ``OMP_NUM_THREADS=1`` avoids it. Also part of ``all``.
   * - ``ducta[databricks]``
     - Databricks Connect. Not part of ``all``: it replaces PySpark (and
       Delta's ``delta`` package), so install it in an environment of its own.
       ``ducta check`` warns when both are installed.
   * - ``ducta[all]``
     - Every extra above except ``databricks``.

Example:

.. code-block:: bash

   pip install "ducta[mlops,spark]"

Reproducible installs
~~~~~~~~~~~~~~~~~~~~~

``pip`` installs the newest versions every range allows, so two installs a month
apart can differ. Each release attaches the exact versions it was tested with, one
file per Python, to its `GitHub release
<https://github.com/faustinolopezramos/ducta/releases>`_:

.. code-block:: bash

   pip install "ducta[all]==X.Y.Z" \
     -c https://github.com/faustinolopezramos/ducta/releases/download/vX.Y.Z/constraints-py3.13.txt

Put the version you install and your Python in the command. Releases published
before Ducta supported Python 3.14 have no constraints files.

Supported versions
------------------

Ducta supports the versions their own projects still support:

* **Python**: every version that has not reached its end of life. A new version is
  added once every dependency ships a build for it and the test suite passes on it
  (Python 3.15 came with pandas 3, the only pandas built for it). A version is dropped in the first minor release after its
  end of life (Python 3.10 ended in October 2026, and is no longer supported).
* **Spark**: the lines Apache still maintains and Delta Lake builds for — today 3.5
  (until November 2027) and 4.2. A new Spark line is added once Delta Lake ships a
  build for it.
* **Java**: the JDKs those Spark lines support (17 and 21).

Every change of this list is announced under *Changed (breaking)* in the
`changelog <https://github.com/faustinolopezramos/ducta/blob/main/CHANGELOG.md>`_.
A weekly job tests the newest release of every dependency, so a release that breaks
Ducta is found before a user finds it (how updates are handled: ``CONTRIBUTING.md``,
*Dependency updates*).

Professional Setup (Recommended)
--------------------------------

For production environments or local development, we highly recommend using a virtual environment to avoid dependency conflicts.

Using venv
~~~~~~~~~~

.. tab-set::

   .. tab-item:: Linux / macOS

      .. code-block:: bash

         python3 -m venv .vh
         source .vh/bin/activate
         pip install --upgrade pip
         pip install ducta

   .. tab-item:: Windows (PowerShell)

      .. code-block:: powershell

         python -m venv .vh
         .\.vh\Scripts\Activate.ps1
         python -m pip install --upgrade pip
         pip install ducta

Using Conda
~~~~~~~~~~~

.. code-block:: bash

   conda create -n ducta_env python=3.11
   conda activate ducta_env
   pip install ducta

Troubleshooting
---------------

Common issues during installation:

* **Command not found**: Ensure your Python scripts folder is in your system PATH.
* **Architecture mismatch**: If using Apple Silicon (M1/M2/M3), ensure you are using an ARM64 version of Python.
* **Proxy issues**: If behind a corporate firewall, use ``--proxy`` or set your ``HTTP_PROXY`` environment variables.

Next: :doc:`getting_started`
