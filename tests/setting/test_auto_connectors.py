"""A local session gets the Delta and Kafka connectors its project uses, for its Spark.

Before, a project had to pin ``spark.jars.packages`` by hand, and a coordinate for
Spark 3.5 (Scala 2.12) broke on PySpark 4 with ``NoClassDefFoundError:
scala/Serializable``. A stream-only project (empty catalog) got no Delta at all, and
a project that listed Kafka lost the automatic Delta jar: its value replaced ours.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from ducta.setting.contexts import Context
from ducta.setting.session import local_kafka_configs, merge_spark_packages

PACKAGES = "spark.jars.packages"


def _context(*, nodes=None, catalog=None, spark_config=None, mode="local", delta_package=None):
    ctx = Context.__new__(Context)
    ctx.execution_mode = mode
    ctx.global_config = {"spark_config": spark_config or {}}
    if delta_package:
        ctx.global_config["delta_package"] = delta_package
    ctx.input_config = catalog or {}
    ctx.output_config = {}
    ctx.nodes_config = nodes or {}
    return ctx


def _stream(input_format, output_format="delta"):
    return {"input": {"format": input_format}, "output": {"format": output_format, "path": "x"}}


@pytest.fixture
def pyspark_version(monkeypatch):
    def set_version(version):
        monkeypatch.setitem(sys.modules, "pyspark", SimpleNamespace(__version__=version))

    return set_version


@pytest.mark.parametrize(
    "version, package",
    [
        ("4.2.0", "org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0"),
        ("3.5.10", "org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.10"),
        ("4.1.1.dev0", "org.apache.spark:spark-sql-kafka-0-10_2.13:4.1.1"),
    ],
)
def test_kafka_connector_matches_the_installed_spark(pyspark_version, version, package):
    pyspark_version(version)
    assert local_kafka_configs() == {PACKAGES: package}


def test_unknown_spark_version_adds_no_kafka(pyspark_version):
    pyspark_version("unknown")
    assert local_kafka_configs() == {}


def test_kafka_to_delta_stream_project_gets_both(pyspark_version):
    pyspark_version("4.2.0")
    config = _context(nodes={"bronze": _stream("kafka")})._get_spark_ml_config()
    assert config[PACKAGES] == (
        "io.delta:delta-spark_4.2_2.13:4.4.1,org.apache.spark:spark-sql-kafka-0-10_2.13:4.2.0"
    )
    assert config["spark.sql.extensions"] == "io.delta.sql.DeltaSparkSessionExtension"


def test_stream_only_project_with_empty_catalog_gets_delta(pyspark_version):
    pyspark_version("3.5.10")
    config = _context(nodes={"silver": _stream("delta_stream")})._get_spark_ml_config()
    assert config[PACKAGES] == "io.delta:delta-spark_2.12:3.2.1"


def test_project_packages_are_merged_not_replaced(pyspark_version):
    pyspark_version("4.2.0")
    config = _context(
        catalog={"t": {"format": "delta"}},
        spark_config={PACKAGES: "com.example:extra_2.13:1.0", "spark.x": "1"},
    )._get_spark_ml_config()
    assert config[PACKAGES] == "com.example:extra_2.13:1.0,io.delta:delta-spark_4.2_2.13:4.4.1"
    assert config["spark.x"] == "1"


def test_project_own_delta_and_kafka_coordinates_win(pyspark_version):
    pyspark_version("4.2.0")
    own = "io.delta:delta-spark_2.12:3.2.1,org.apache.spark:spark-sql-kafka-0-10_2.12:3.5.3"
    config = _context(
        nodes={"bronze": _stream("kafka")}, spark_config={PACKAGES: own}
    )._get_spark_ml_config()
    assert config[PACKAGES] == own


def test_delta_package_setting_still_chooses_the_delta_build(pyspark_version):
    pyspark_version("4.2.0")
    config = _context(
        catalog={"t": {"format": "delta"}}, delta_package="io.delta:mirror:1"
    )._get_spark_ml_config()
    assert config[PACKAGES] == "io.delta:mirror:1"


def test_no_connector_used_no_packages(pyspark_version):
    pyspark_version("4.2.0")
    config = _context(catalog={"t": {"format": "parquet"}})._get_spark_ml_config()
    assert PACKAGES not in config


def test_remote_session_gets_nothing_automatic(pyspark_version):
    pyspark_version("4.2.0")
    config = _context(nodes={"b": _stream("kafka")}, mode="databricks")._get_spark_ml_config()
    assert config == {}


def test_merge_keeps_order_and_drops_duplicates():
    assert merge_spark_packages("a:b:1, c:d:2", "a:b:1", None, "e:f:3") == "a:b:1,c:d:2,e:f:3"


def test_a_delta_companion_does_not_stand_for_delta():
    delta = "io.delta:delta-spark_4.2_2.13:4.4.1"
    for own in ("io.delta:delta-sharing-spark_2.13:4.0.0", "io.delta:delta-storage:4.0.0"):
        assert merge_spark_packages(own, delta) == f"{own},{delta}"


@pytest.mark.parametrize("setting", ["spark.jars", "spark.driver.extraClassPath"])
def test_a_connector_given_as_a_jar_is_not_downloaded(pyspark_version, setting):
    """Without internet, asking Maven for it stopped the session from starting."""
    pyspark_version("4.2.0")
    jar = "/opt/jars/spark-sql-kafka-0-10_2.13-4.2.0.jar"
    config = _context(
        nodes={"b": _stream("kafka", "parquet")}, spark_config={setting: jar}
    )._get_spark_ml_config()
    assert config == {setting: jar}


def test_an_empty_packages_setting_downloads_nothing(pyspark_version):
    pyspark_version("4.2.0")
    config = _context(
        nodes={"b": _stream("kafka")}, spark_config={PACKAGES: ""}
    )._get_spark_ml_config()
    assert PACKAGES not in config
    assert config["spark.sql.extensions"] == "io.delta.sql.DeltaSparkSessionExtension"
