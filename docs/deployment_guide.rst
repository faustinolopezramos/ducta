Deployment
==========

Ducta runs where your pipelines run: a scheduler calls ``ducta start`` and reads
its exit code. There is no long-running Ducta process to deploy. The web app, its
API and the AI tools are the separate **ducta-server** package, deployed on its own
(``pip install ducta-server``; its repository has the server's deployment guide).

Run it from a scheduler
-----------------------

.. code-block:: bash

   # cron, Airflow (BashOperator), Prefect, a CI job…
   ducta start --env prod --pipeline gold.sales --start-date 2026-11-01 --end-date 2026-11-01

Alert on a non-zero exit code and retry on ``7`` (another run holds the lock);
see :doc:`cli_usage` for every exit code. In ``prod``, keep run certificates signed
(``DUCTA_CERTIFICATE_KEY``) and ``evidence_level: required`` or ``signed`` (see
:doc:`best_practices`).

The container image
-------------------

The repository builds one image, the engine and the CLI with Spark and MLOps
extras, running as a non-root user:

.. code-block:: bash

   docker build --target cli -t ducta:latest .
   docker run --rm -v "$PWD:/ducta/project" -w /ducta/project ducta:latest \
       start --env prod --pipeline gold.sales

``docker build --target dev`` builds a contributor environment (Java, Spark and
every dependency installed; mount the repository and run ``pytest``).

Cloud Storage Access (IAM)
~~~~~~~~~~~~~~~~~~~~~~~~~~

Do not store static cloud keys in containers or CI. Assign cloud IAM roles to the host
that runs ``ducta start``:

- **Amazon AWS**: Assign an **IAM Instance Profile** (EC2) or **IRSA** (EKS) with permissions on your S3 buckets.
- **Microsoft Azure**: Enable **Managed Identity** on the VM or Container App and assign the **Storage Blob Data Contributor** role on the storage account.
- **Google Cloud**: Assign an IAM **Service Account** with **Storage Object Admin** permissions to the Compute Engine instance.

Ducta hands a dataset's URI to the engine as written, so what reads it depends on
where pipelines run:

- **Local Spark** (``settings.mode: local``) has no
  cloud filesystem built in: ``s3://`` fails with *No FileSystem for scheme "s3"*.
  Add your cloud's Hadoop connector to ``settings.spark_config``
  (``spark.jars.packages``, e.g. ``org.apache.hadoop:hadoop-aws`` for ``s3a://``)
  and use its scheme.
- **Databricks** reads ``s3://``, ``abfss://`` and ``gs://`` natively.
- ``ducta quality run`` and ``ducta profile`` read their ``--input`` file with
  pandas, through fsspec: ``s3fs``, ``adlfs`` or ``gcsfs``.

``boto3`` is needed only for a run lock kept on S3
(``settings.run_lock: {backend: storage, dir: s3://…}``).

.. code-block:: yaml

   silver.sales.orders:
     format: parquet
     path: s3a://company-datalake/silver/sales/orders/

Local Cloud Authentication
~~~~~~~~~~~~~~~~~~~~~~~~~~

Log in with your corporate cloud CLI:

.. code-block:: bash

   # AWS
   aws configure
   # or with SSO:
   aws sso login --profile company-profile

   # Azure
   az login

   # Google Cloud
   gcloud auth application-default login
