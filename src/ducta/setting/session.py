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
"""

import atexit
import contextlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set

from loguru import logger  # type: ignore


class SparkSessionManager:
    """
    Manager for Spark sessions with lifecycle management, cleanup, and memory leak prevention.
    """

    _sessions: Dict[str, Any] = {}
    _session_metadata: Dict[str, Dict[str, Any]] = {}
    _lock = threading.RLock()
    _cleanup_registered = False
    _session_timeout = 3600  # 1 hour default
    #: The key whose ``ml_config`` the JVM session currently carries, and those settings.
    _conf_owner: Optional[str] = None
    _owner_conf: Dict[str, str] = {}

    @classmethod
    def _register_cleanup(cls) -> None:
        """Register cleanup handler to run at program exit."""
        with cls._lock:
            if not cls._cleanup_registered:
                atexit.register(cls.cleanup_all)
                cls._cleanup_registered = True
                logger.debug("Registered SparkSessionManager cleanup handler")

    @classmethod
    def _generate_session_key(
        cls,
        mode: str,
        ml_config: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Generate a unique key for session caching based on configuration.

        Uses json.dumps for hashing so nested dicts/lists in ml_config
        (which are not hashable) do not raise TypeError.
        """
        try:
            config_str = json.dumps(ml_config or {}, sort_keys=True, default=str)
        except (TypeError, ValueError):
            config_str = str(sorted((ml_config or {}).items()))
        return f"{mode}_{hash(config_str)}"

    @classmethod
    def get_or_create_session(
        cls,
        mode: Literal["local", "databricks", "distributed"] = "databricks",
        ml_config: Optional[Dict[str, Any]] = None,
        force_new: bool = False,
    ):
        """Get existing session or create new one with thread-safe caching."""
        cls._register_cleanup()

        session_key = cls._generate_session_key(mode, ml_config)

        with cls._lock:
            if not force_new and session_key in cls._sessions:
                session = cls._sessions[session_key]
                if cls._is_session_valid(session, session_key):
                    logger.debug("Reusing existing Spark session: {}", session_key)
                    cls._update_session_access_time(session_key)
                    cls._align_session_conf(session, session_key, mode, ml_config)
                    return session
                else:
                    logger.info("Existing session invalid, creating new one: {}", session_key)
                    cls._cleanup_session(session_key)

            logger.info("Creating new Spark session: {} (mode={})", session_key, mode)
            session = SparkSessionFactory.create_session(mode, ml_config)

            cls._sessions[session_key] = session
            cls._session_metadata[session_key] = {
                "created_at": time.time(),
                "last_accessed": time.time(),
                "mode": mode,
                "ml_config": ml_config,
            }
            cls._align_session_conf(session, session_key, mode, ml_config)

            return session

    @classmethod
    def _align_session_conf(
        cls,
        session: Any,
        session_key: str,
        mode: str,
        ml_config: Optional[Dict[str, Any]],
    ) -> None:
        """Give this configuration a session free of the previous configuration's settings.

        A process has one JVM session, whatever the key: in the API server every project
        runs on it, and what one project set in ``spark_config`` stayed for the next (a
        ``partitionOverwriteMode: dynamic`` turned another project's overwrite into a
        partial one). Runs there are serial, so settings can change between them.

        Settings fixed when the JVM starts (``spark.jars.packages``…) cannot change: a
        different value is reported. Databricks sessions are remote and are left alone.
        """
        if mode == "databricks" or cls._conf_owner == session_key:
            return
        wanted = {
            k: str(v).lower() if isinstance(v, bool) else str(v)
            for k, v in (ml_config or {}).items()
            if k not in SparkSessionFactory.PROTECTED_CONFIGS
        }
        first_session = cls._conf_owner is None
        previous = cls._owner_conf
        cls._conf_owner, cls._owner_conf = session_key, wanted
        if first_session:
            return  # the builder has just applied them

        defaults = {
            **SparkSessionFactory.PERFORMANCE_CONFIGS,
            **SparkSessionFactory.LOCAL_DEFAULT_CONFIGS,
        }
        conf = session.conf
        for key in set(previous) - set(wanted):
            try:
                if not conf.isModifiable(key):
                    continue
                if key in defaults:
                    conf.set(key, str(defaults[key]))
                else:
                    conf.unset(key)
            except Exception:  # noqa: BLE001 — the name only: values can carry secrets
                logger.debug("Could not restore Spark config {}", key, exc_info=True)
        for key, value in wanted.items():
            try:
                if conf.isModifiable(key):
                    conf.set(key, value)
                elif conf.get(key, None) != value:
                    logger.warning(
                        "Spark config '{}' is fixed when the JVM starts: this process keeps "
                        "the value it started with. Restart it to change it.",
                        key,
                    )
            except Exception:  # noqa: BLE001 — as above
                logger.debug("Could not apply Spark config {}", key, exc_info=True)

    @classmethod
    def _is_session_valid(cls, session: Any, session_key: str) -> bool:
        """Check if a session is still valid and active."""
        try:
            if session is None or session_key not in cls._session_metadata:
                return False
            if not cls._check_session_timeout(session_key):
                return False
            _ = session.version
            return True
        except Exception as e:  # noqa: BLE001 — logged: Spark session cleanup is best-effort
            logger.debug("Session validation failed for {}: {}", session_key, e)
            return False

    @classmethod
    def _check_session_timeout(cls, session_key: str) -> bool:
        """Check if session has timed out.

        Only idle sessions time out: ``last_accessed`` moves when a Context asks for the
        session, not while a stream runs on it, so a session with a live query is
        in use however long ago it was handed out.
        """
        metadata = cls._session_metadata[session_key]
        elapsed = time.time() - metadata.get("last_accessed", 0)
        if elapsed > cls._session_timeout:
            if cls._has_active_streams(cls._sessions.get(session_key)):
                metadata["last_accessed"] = time.time()
                return True
            logger.warning(
                "Session {} timed out ({:.0f}s > {}s)",
                session_key,
                elapsed,
                cls._session_timeout,
            )
            return False
        return True

    @classmethod
    def _update_session_access_time(cls, session_key: str) -> None:
        """Update last access time for a session."""
        if session_key in cls._session_metadata:
            cls._session_metadata[session_key]["last_accessed"] = time.time()

    @classmethod
    def _has_active_streams(cls, session: Any) -> bool:
        """Whether a structured-streaming query is running on ``session`` (never raises)."""
        if session is None:
            return False
        try:
            streams = getattr(session, "streams", None)
            active = getattr(streams, "active", []) if streams is not None else []
            if not isinstance(active, (list, tuple, set)):
                active = list(active)
            for query in active:
                is_active = getattr(query, "isActive", None)
                if bool(is_active() if callable(is_active) else is_active):
                    return True
        except Exception:  # noqa: BLE001 — falls back: Spark session cleanup is best-effort
            return False
        return False

    @classmethod
    def _shared_with_other_key(cls, session: Any, session_key: str) -> bool:
        """Whether another cached key is backed by the same Spark session or context.

        ``getOrCreate()`` hands different ``ml_config`` keys one JVM session, so
        stopping it for one key would pull it from under the others.
        """

        def context_of(candidate: Any) -> Any:
            try:
                return getattr(candidate, "sparkContext", None)
            except Exception:  # noqa: BLE001 — falls back: Spark session cleanup is best-effort
                return None

        context = context_of(session)
        for key, other in cls._sessions.items():
            if key == session_key:
                continue
            if other is session or (context is not None and context_of(other) is context):
                return True
        return False

    @classmethod
    def _cleanup_session(cls, session_key: str) -> None:
        """Cleanup a specific session."""
        if session_key in cls._sessions:
            session = cls._sessions.pop(session_key)
            cls._session_metadata.pop(session_key, None)
            if cls._shared_with_other_key(session, session_key):
                logger.debug(
                    "Spark session of {} is shared with another key: not stopped", session_key
                )
                return
            cls._conf_owner, cls._owner_conf = None, {}  # the next session starts clean
            try:
                cls._stop_session_quietly(session)
                logger.debug("Stopped Spark session: {}", session_key)
            except (ValueError, OSError):
                pass
            except Exception as e:  # noqa: BLE001 — logged: Spark session cleanup is best-effort
                logger.warning("Error stopping session {}: {}", session_key, e)

    @classmethod
    def _stop_session_quietly(cls, session: Any) -> None:
        """Stop active streaming queries and then stop a Spark session."""
        cls._stop_active_streams_quietly(session)

        if sys.platform == "win32":
            with open(os.devnull, "w", encoding="utf-8") as devnull:
                with contextlib.redirect_stderr(devnull):
                    session.stop()
            time.sleep(0.3)
        else:
            session.stop()

    @classmethod
    def _stop_active_streams_quietly(cls, session: Any, timeout_seconds: float = 5.0) -> None:
        """Best-effort graceful shutdown for active Structured Streaming queries."""
        try:
            streams = getattr(session, "streams", None)
            active_queries = getattr(streams, "active", []) if streams is not None else []
        except Exception:  # noqa: BLE001 — falls back: Spark session cleanup is best-effort
            return

        if not isinstance(active_queries, (list, tuple, set)):
            try:
                active_queries = list(active_queries)
            except TypeError:
                return

        for query in list(active_queries or []):
            try:
                is_active_attr = getattr(query, "isActive", None)
                is_active = bool(is_active_attr() if callable(is_active_attr) else is_active_attr)
                if not is_active:
                    continue

                query.stop()
                await_termination = getattr(query, "awaitTermination", None)
                if callable(await_termination):
                    await_termination(timeout_seconds)
            except TypeError:
                try:
                    query.awaitTermination()  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 — ignored: Spark session cleanup is best-effort
                    pass
            except Exception as e:  # noqa: BLE001 — logged: Spark session cleanup is best-effort
                logger.debug("Could not stop active streaming query gracefully: {}", e)

    @classmethod
    def cleanup_all(cls) -> None:
        """Cleanup all managed sessions."""
        with cls._lock:
            if not sys.is_finalizing():
                try:
                    logger.debug("Cleaning up {} Spark session(s)", len(cls._sessions))
                except (ValueError, OSError):
                    pass
            for session_key in tuple(cls._sessions):
                cls._cleanup_session(session_key)
            cls._sessions.clear()
            cls._session_metadata.clear()

    @classmethod
    def get_session_info(cls, check_health: bool = False) -> Dict[str, Dict[str, Any]]:
        """Get information about all active sessions."""
        with cls._lock:
            info = {}
            current_time = time.time()
            for key, metadata in cls._session_metadata.items():
                age = current_time - metadata.get("created_at", current_time)
                last_access_age = current_time - metadata.get("last_accessed", current_time)
                is_valid = (
                    cls._is_session_valid(cls._sessions.get(key), key)
                    if check_health
                    else key in cls._sessions
                )
                info[key] = {
                    "mode": metadata.get("mode"),
                    "age_seconds": age,
                    "last_access_seconds_ago": last_access_age,
                    "is_valid": is_valid,
                }
            return info


#: Delta Lake release built for each Spark minor. Spark 4 is Scala 2.13, and from
#: Delta 4.1 there is one artifact per Spark minor (``delta-spark_4.2_2.13``).
#: Merge verified on 4.2 and 3.5; 4.1 and 4.0 are the builds Delta publishes for them.
_DELTA_FOR_SPARK = {
    "4.2": "io.delta:delta-spark_4.2_2.13:4.4.1",
    "4.1": "io.delta:delta-spark_4.1_2.13:4.4.1",
    "4.0": "io.delta:delta-spark_2.13:4.0.1",
    "3.5": "io.delta:delta-spark_2.12:3.2.1",
    "3.4": "io.delta:delta-core_2.12:2.4.0",
}


def local_delta_configs(package: Optional[str] = None) -> Dict[str, str]:
    """Spark settings that enable Delta Lake in a local session.

    ``package`` overrides the Maven coordinate; by default it is the Delta
    release matching the installed PySpark. (The ``delta-spark`` *Python*
    package's own version is not used: it can be newer than the Spark it runs
    on, and a Delta 4.x jar does not load on Spark 3.5.)
    """
    if not package:
        try:
            import pyspark  # type: ignore

            minor = ".".join(pyspark.__version__.split(".")[:2])
        except Exception:  # noqa: BLE001
            minor = ""
        package = _DELTA_FOR_SPARK.get(minor)
        if package is None:
            logger.warning(
                "No known Delta Lake build for PySpark {}; set global_config.delta_package "
                "to the io.delta Maven coordinate for your Spark version.",
                minor or "?",
            )
            return {}
    return {
        "spark.jars.packages": package,
        "spark.sql.extensions": "io.delta.sql.DeltaSparkSessionExtension",
        "spark.sql.catalog.spark_catalog": "org.apache.spark.sql.delta.catalog.DeltaCatalog",
    }


def local_kafka_configs() -> Dict[str, str]:
    """The Kafka connector for the installed PySpark, for a local session.

    Spark publishes ``spark-sql-kafka-0-10`` with every release, built for Spark's own
    Scala: ``_2.13:4.2.0`` for PySpark 4.2.0, ``_2.12:3.5.3`` for 3.5.3. A connector
    of another Scala resolves and then fails on its first read
    (``NoClassDefFoundError: scala/Serializable``).
    """
    import re

    from ducta.spark_jvm import scala_suffix

    try:
        import pyspark  # type: ignore

        match = re.match(r"\d+\.\d+\.\d+", pyspark.__version__)
    except Exception:  # noqa: BLE001
        match = None
    if match is None:
        logger.warning(
            "Unknown PySpark version: add the Kafka connector yourself, "
            "settings.spark_config 'spark.jars.packages: "
            "org.apache.spark:spark-sql-kafka-0-10_<scala>:<spark version>'."
        )
        return {}
    version = match.group(0)
    return {
        "spark.jars.packages": (
            f"org.apache.spark:spark-sql-kafka-0-10_{scala_suffix(version)}:{version}"
        )
    }


def _package_family(coordinate: str) -> str:
    """What a Maven coordinate provides, so that two builds of it are not both loaded."""
    group, _, rest = coordinate.partition(":")
    artifact = rest.split(":", 1)[0]
    # Delta itself (delta-core up to 2.4), not its companions: delta-sharing-spark,
    # delta-iceberg or delta-storage do not bring the Delta data source.
    if artifact.startswith(("delta-spark_", "delta-core_")):
        return "delta"
    if artifact.startswith("spark-sql-kafka-0-10"):
        return "kafka"
    if group == "io.delta" and not artifact.startswith("delta-"):
        return "delta"  # a mirror's own name
    return coordinate.rsplit(":", 1)[0]


def provided_connectors(spark_config: Dict[str, Any]) -> Set[str]:
    """The connectors (``delta``, ``kafka``) the project already has as jar files.

    They are in ``spark.jars`` or a driver class path, or in PySpark's own ``jars``
    folder: how a machine without internet runs. Downloading them again from Maven
    stopped the session from starting there.
    """
    import glob
    import os

    entries: List[str] = []
    for part in str(spark_config.get("spark.jars") or "").split(","):
        entries.append(part.strip())
    for part in str(spark_config.get("spark.driver.extraClassPath") or "").split(os.pathsep):
        entries.append(part.strip())
    try:
        import pyspark  # type: ignore

        home = os.path.dirname(getattr(pyspark, "__file__", None) or "")
    except ImportError:
        home = ""
    if home:
        entries.append(os.path.join(home, "jars", "*"))
    names: List[str] = []
    for entry in filter(None, entries):
        local = entry[len("file://") :] if entry.startswith("file://") else entry
        names += [os.path.basename(p) for p in glob.glob(local)] or [os.path.basename(local)]
    found = set()
    for name in names:
        if "spark-sql-kafka-0-10" in name:
            found.add("kafka")
        elif "delta-spark_" in name or "delta-core_" in name:
            found.add("delta")
    return found


def merge_spark_packages(user: Optional[str], *automatic: Optional[str]) -> str:
    """``spark.jars.packages``: the project's own, then each automatic one it lacks.

    The project's coordinate for Delta or Kafka wins over the automatic one (it may be
    a mirror or another build); every other automatic package is added, not dropped.
    """
    merged = [p.strip() for p in str(user or "").split(",") if p.strip()]
    families = {_package_family(p) for p in merged}
    for value in automatic:
        for package in (p.strip() for p in str(value or "").split(",") if p.strip()):
            if _package_family(package) not in families:
                merged.append(package)
                families.add(_package_family(package))
    return ",".join(merged)


class SparkSessionFactory:
    """
    Factory for creating Spark sessions based on the execution mode with ML optimizations.
    """

    @classmethod
    def get_session(
        cls,
        mode: Literal["local", "databricks", "distributed"] = "databricks",
        ml_config: Optional[Dict[str, Any]] = None,
    ):
        """Get or create a Spark session, delegating to SparkSessionManager for full
        lifecycle management (per-config caching, timeout detection, cleanup).
        """
        return SparkSessionManager.get_or_create_session(mode=mode, ml_config=ml_config)

    #: Settings a project's ``spark_config`` cannot change: the cluster's sizing, which
    #: belongs to whoever runs the cluster, and the security settings. (The number of
    #: shuffle partitions is a project's own tuning: a local session starts at 2 and a
    #: ``spark_config`` value replaces it.)
    PROTECTED_CONFIGS: frozenset = frozenset(
        [
            "spark.executor.memory",
            "spark.driver.memory",
            "spark.master",
            "spark.submit.deployMode",
            "spark.dynamicAllocation.enabled",
            "spark.executor.instances",
            # SECURITY_CONFIGS: a project's spark_config cannot turn them back.
            "spark.sql.variable.substitute",
        ]
    )

    #: Settings a local session always gets, applied last. With substitution on, Spark
    #: itself replaces ``${env:NAME}`` in any SQL text with the process's environment (a
    #: signing key, a database URL). Ducta resolves its own ``${...}`` when the project
    #: loads and refuses any left over (:func:`ducta.gate.sql.spark_variable_problem`);
    #: this is the second barrier. Remote (Databricks) sessions rely on the first.
    SECURITY_CONFIGS: Dict[str, str] = {"spark.sql.variable.substitute": "false"}

    _JAVA_ADD_OPENS = (
        "--add-opens=java.base/java.nio=ALL-UNNAMED "
        "--add-opens=java.base/sun.nio.ch=ALL-UNNAMED "
        "--add-opens=java.base/java.util=ALL-UNNAMED "
        "--add-opens=java.base/java.lang=ALL-UNNAMED "
        "--add-opens=java.base/java.lang.reflect=ALL-UNNAMED "
        "--add-opens=java.base/java.util.concurrent=ALL-UNNAMED "
        "--add-opens=java.base/java.util.concurrent.atomic=ALL-UNNAMED "
        "--add-opens=java.base/java.net=ALL-UNNAMED "
        "--add-opens=java.base/java.text=ALL-UNNAMED "
        "--add-opens=java.sql/java.sql=ALL-UNNAMED"
    )

    PERFORMANCE_CONFIGS: Dict[str, Any] = {
        "spark.scheduler.mode": "FAIR",
        "spark.sql.adaptive.enabled": "true",
        "spark.sql.adaptive.coalescePartitions.enabled": "true",
        "spark.sql.adaptive.skewJoin.enabled": "true",
        "spark.sql.streaming.metricsEnabled": "true",
        "spark.sql.streaming.stateStore.providerClass": "org.apache.spark.sql.execution.streaming.state.RocksDBStateStoreProvider",
        "spark.sql.streaming.stateStore.rocksdb.changelogCheckpointing.enabled": "true",
        "spark.databricks.delta.properties.defaults.enableChangeDataFeed": "true",
        "spark.sql.execution.arrow.pyspark.enabled": "true",
        "spark.sql.execution.arrow.pyspark.fallback.enabled": "true",
        "spark.sql.streaming.stateStore.rocksdb.blockCacheSize": "256mb",
        "spark.sql.streaming.stateStore.rocksdb.lockAcquireTimeoutMs": "60000",
        "spark.sql.streaming.stateStore.rocksdb.useBloomFilter": "true",
        "spark.sql.streaming.stateStore.rocksdb.compactOnClose": "true",
        "spark.driver.extraJavaOptions": _JAVA_ADD_OPENS,
        "spark.executor.extraJavaOptions": _JAVA_ADD_OPENS,
    }

    LOCAL_DEFAULT_CONFIGS: Dict[str, Any] = {
        "spark.sql.shuffle.partitions": "2",
        "spark.default.parallelism": "2",
        "spark.ui.enabled": "false",
    }

    @classmethod
    def _apply_configs(cls, builder: Any, configs: Dict[str, Any]) -> Any:
        """Apply a flat dict of Spark config keys/values to the builder."""
        for k, v in configs.items():
            try:
                builder = builder.config(k, v)
            except Exception as e:  # noqa: BLE001 — one bad key must not stop the session
                # Dropped silently before: a session then ran without the user's setting.
                logger.warning("Spark config '{}' was not applied: {}", k, e)
        return builder

    @staticmethod
    def _apply_jdbc_jars(builder: Any) -> Any:
        """Register JDBC driver JARs (declarative ingestion) on the Spark classpath."""
        try:
            from ducta.gate.gateway.spark_setup import collect_jdbc_jars

            jars = collect_jdbc_jars()
            if jars:
                builder = builder.config("spark.jars", ",".join(jars))
                logger.info("Registered {} JDBC driver JAR(s) with Spark", len(jars))
        except Exception as e:  # noqa: BLE001 — logged: Spark session cleanup is best-effort
            logger.debug("Could not register JDBC driver JARs: {}", e)
        return builder

    @staticmethod
    def create_session(
        mode: Literal["local", "databricks", "distributed"] = "databricks",
        ml_config: Optional[Dict[str, Any]] = None,
    ):
        """Create a Spark session based on the specified mode with ML configurations."""
        logger.debug(f"Attempting to create Spark session in {mode} mode")

        if ml_config:
            logger.debug("Applying ML-specific Spark configurations")

        normalized = str(mode).lower()

        if normalized in ("databricks", "distributed"):
            return SparkSessionFactory._create_databricks_session(ml_config)
        elif normalized == "local":
            return SparkSessionFactory._create_local_session(ml_config)
        else:
            raise ValueError(
                f"Invalid execution mode: {mode}. Use 'local', 'databricks' or 'distributed'."
            )

    @staticmethod
    def _create_databricks_session(ml_config: Optional[Dict[str, Any]] = None):
        """
        Create a Databricks Connect session for remote execution with ML configs.
        """
        try:
            from databricks.connect import DatabricksSession  # type: ignore
            from databricks.sdk.core import Config  # type: ignore

            config = Config()

            SparkSessionFactory._validate_databricks_config(config)

            logger.info("Creating remote session with Databricks Connect")
            builder = DatabricksSession.builder.remote(
                host=config.host, token=config.token, cluster_id=config.cluster_id
            )

            builder = SparkSessionFactory._apply_configs(
                builder, SparkSessionFactory.PERFORMANCE_CONFIGS
            )

            if ml_config:
                builder = SparkSessionFactory._apply_ml_configs(builder, ml_config)

            return builder.getOrCreate()

        except ImportError as e:
            logger.error(f"Databricks Connect not installed: {str(e)}")
            raise
        except ValueError as e:
            logger.error(f"Invalid configuration: {str(e)}")
            raise
        except RuntimeError as e:
            logger.error(f"Connection failed: {str(e)}")
            raise
        except Exception as e:
            logger.critical(f"Unhandled exception: {str(e)}")
            raise RuntimeError("Critical error creating session") from e

    @staticmethod
    def _create_local_session(ml_config: Optional[Dict[str, Any]] = None):
        """Create a local Spark session with ML optimizations."""
        from ducta.runtime_check import config_warnings, stack_warnings

        # Before Spark fails on it (often much later), or gives other results elsewhere.
        for warning in (*stack_warnings(), *config_warnings(ml_config)):
            logger.warning(warning)
        try:
            from pyspark.sql import SparkSession  # type: ignore

            os.environ.setdefault("PYSPARK_PYTHON", sys.executable)
            builder = SparkSession.builder.appName("DuctaLocal").master("local[*]")

            builder = SparkSessionFactory._apply_configs(
                builder, SparkSessionFactory.PERFORMANCE_CONFIGS
            )
            builder = SparkSessionFactory._apply_configs(
                builder, SparkSessionFactory.LOCAL_DEFAULT_CONFIGS
            )
            builder = SparkSessionFactory._apply_jdbc_jars(builder)
            quiet = _quiet_log4j_file()
            if quiet is not None:
                builder = builder.config(
                    "spark.driver.extraJavaOptions",
                    f"{SparkSessionFactory._JAVA_ADD_OPENS} -Dlog4j2.configurationFile={quiet.as_uri()}",
                )

            if ml_config and isinstance(ml_config, dict):
                builder = SparkSessionFactory._apply_ml_configs(builder, ml_config)
            builder = SparkSessionFactory._apply_configs(
                builder, SparkSessionFactory.SECURITY_CONFIGS
            )

            _mute_pyspark_error_echo()
            return builder.getOrCreate()
        except Exception as e:
            SparkSessionFactory._raise_if_databricks_connect_shadows_pyspark(e)
            logger.error("Session creation failed", exc_info=True)
            raise

    @staticmethod
    def _raise_if_databricks_connect_shadows_pyspark(error: Exception) -> None:
        """Re-raise a local-session failure as an actionable install diagnostic."""
        if "Only remote Spark sessions" not in str(error):
            return
        raise RuntimeError(
            "Local Spark mode is unavailable because 'databricks-connect' has "
            "replaced the 'pyspark' package in this environment. The two cannot "
            "coexist: databricks-connect installs its own 'pyspark' module that "
            "supports remote Databricks sessions only.\n"
            "  • To run locally:     pip uninstall -y databricks-connect && "
            "pip install --force-reinstall 'pyspark>=3.5,<4'\n"
            "  • To use Databricks:  keep databricks-connect and set mode: "
            "databricks (not 'local') in global_config.\n"
            "Install 'ducta[spark]' or 'ducta[databricks]' — never both."
        ) from error

    @staticmethod
    def _validate_databricks_config(config) -> None:
        """Validate required Databricks configuration parameters."""
        required = ["host", "token", "cluster_id"]
        missing = [k for k in required if not getattr(config, k, None)]
        if missing:
            raise ValueError(f"Missing Databricks config values: {', '.join(missing)}")

    @staticmethod
    def _apply_ml_configs(builder: Any, ml_config: Dict[str, Any]) -> Any:
        """Apply ML-related configurations to the Spark builder."""
        protected = SparkSessionFactory.PROTECTED_CONFIGS
        for k, v in (ml_config or {}).items():
            if k in protected:
                logger.warning("Skipping ML config '{}' because it's in PROTECTED_CONFIGS", k)
                continue
            try:
                builder = builder.config(k, v)
            except Exception:  # noqa: BLE001 — logged: Spark session cleanup is best-effort
                # The name only: Spark settings carry keys and tokens (`fs.s3a.secret.key`…).
                logger.debug("Failed to apply Spark config {}", k, exc_info=True)
        return builder


#: The JVM's own console logging when the CLI asks for quiet (``DUCTA_SPARK_QUIET``).
#: Root and ``org.apache.spark`` at the same level: Spark prints "Setting default
#: log level…" whenever they differ. Errors still reach Python as exceptions.
_QUIET_LOG4J2 = """\
rootLogger.level = fatal
rootLogger.appenderRef.stderr.ref = console
appender.console.type = Console
appender.console.name = console
appender.console.target = SYSTEM_ERR
appender.console.layout.type = PatternLayout
appender.console.layout.pattern = %d{yy/MM/dd HH:mm:ss} %p %c{1}: %m%n%ex
logger.spark.name = org.apache.spark
logger.spark.level = fatal
"""


#: ``DUCTA_SPARK_QUIET=known``: Spark keeps logging at WARN, except a few warnings that are
#: noise on a local run and say nothing the user can act on. Everything else Spark
#: warns about, and every error, still reaches the terminal.
_KNOWN_NOISE_LOG4J2 = """\
rootLogger.level = warn
rootLogger.appenderRef.stderr.ref = console
appender.console.type = Console
appender.console.name = console
appender.console.target = SYSTEM_ERR
appender.console.layout.type = PatternLayout
appender.console.layout.pattern = %d{yy/MM/dd HH:mm:ss} %p %c{1}: %m%n%ex
logger.spark.name = org.apache.spark
logger.spark.level = warn
# "Your hostname … resolves to a loopback address": every laptop.
logger.hostname.name = org.apache.spark.util.Utils
logger.hostname.level = error
# "Unable to load native-hadoop library": the pure-Java fallback is fine.
logger.nativehadoop.name = org.apache.hadoop.util.NativeCodeLoader
logger.nativehadoop.level = error
# "To enable non-built-in garbage collector(s)…": printed in the middle of the live table.
logger.gcmetrics.name = org.apache.spark.metrics.GarbageCollectionMetrics
logger.gcmetrics.level = error
# "spark.sql.adaptive.enabled is not supported in streaming…": Spark disables it itself.
# Spark 4.2 moved the class into `.runtime`; both names are listed.
logger.adaptive.name = org.apache.spark.sql.execution.streaming.ResolveWriteToStream
logger.adaptive.level = error
logger.adaptive42.name = org.apache.spark.sql.execution.streaming.runtime.ResolveWriteToStream
logger.adaptive42.level = error
# "Truncated the string representation of a plan": Spark shortening its own debug text.
logger.truncated.name = org.apache.spark.util.SparkStringUtils
logger.truncated.level = error
# "Failed to cancel job group … Cannot find active jobs": stopping a stream between
# micro-batches. Only that message: the scheduler's other warnings still show.
logger.dagcancel.name = org.apache.spark.scheduler.DAGScheduler
logger.dagcancel.level = warn
logger.dagcancel.filter.cancel.type = RegexFilter
logger.dagcancel.filter.cancel.regex = .*Failed to cancel job group.*
logger.dagcancel.filter.cancel.onMatch = DENY
logger.dagcancel.filter.cancel.onMismatch = NEUTRAL
# "scheduler pool … has not been configured": the per-node pools Ducta creates on purpose.
logger.fairpool.name = org.apache.spark.scheduler.FairSchedulableBuilder
logger.fairpool.level = error
"""


#: PySpark 4 loggers that print every failed query to stderr as one JSON line (one
#: such line was 18,892 characters, with the JVM stack) the moment the exception is
#: created, before Ducta reports the same message and SQL fragment itself.
_PYSPARK_ERROR_ECHO = ("SQLQueryContextLogger", "DataFrameQueryContextLogger")


def _mute_pyspark_error_echo() -> None:
    """Keep PySpark 4's JSON copy of a query error off a local run's console.

    The loggers must be PySparkLogger instances: PySpark calls them with keyword
    fields (``errorClass=…``) that a plain ``logging.Logger`` rejects, so they are
    created through PySpark and only their level is raised. Spark 3.5 has neither.
    """
    try:
        from pyspark.logger import PySparkLogger  # type: ignore
    except ImportError:
        return
    import logging

    for name in _PYSPARK_ERROR_ECHO:
        PySparkLogger.getLogger(name).setLevel(logging.CRITICAL)


def _quiet_log4j_file() -> Optional[Path]:
    """A log4j2 file for the JVM's console, chosen by ``DUCTA_SPARK_QUIET``.

    The JVM writes straight to the terminal — hostname warnings, native-hadoop,
    an unconfigured scheduler pool for every node — before and outside any
    Python logging, so only its own configuration can quiet it. ``1`` silences
    it entirely (the compact view); ``known`` only the warnings listed above.
    Applied to local sessions only: on a cluster the hostname warning can point at
    a real misconfiguration.
    """
    mode = os.environ.get("DUCTA_SPARK_QUIET", "").lower()
    if mode in ("1", "true", "yes"):
        name, content = "ducta-spark-quiet-log4j2.properties", _QUIET_LOG4J2
    elif mode == "known":
        name, content = "ducta-spark-known-noise-log4j2.properties", _KNOWN_NOISE_LOG4J2
    else:
        return None
    try:
        import tempfile

        path = Path(tempfile.gettempdir()) / name
        if not path.is_file() or path.read_text(encoding="utf-8") != content:
            path.write_text(content, encoding="utf-8")
        return path
    except OSError:
        return None
