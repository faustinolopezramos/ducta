"""A local session Ducta builds never lets Spark substitute ``${env:NAME}`` (review
2026-12-08): the second barrier behind ``ducta.gate.sql.spark_variable_problem``."""

from __future__ import annotations

from ducta.setting.session import SparkSessionFactory

KEY = "spark.sql.variable.substitute"


def test_substitution_is_off_and_spark_config_cannot_turn_it_on(spark):
    # getOrCreate hands back the shared test session, with Ducta's settings applied.
    session = SparkSessionFactory._create_local_session({KEY: "true"})
    try:
        assert session.conf.get(KEY) == "false"
        assert session.sql("SELECT '${env:HOME}' AS v").collect()[0][0] == "${env:HOME}"
    finally:
        session.conf.unset(KEY)


def test_it_is_a_protected_setting():
    assert KEY in SparkSessionFactory.PROTECTED_CONFIGS
    assert SparkSessionFactory.SECURITY_CONFIGS == {KEY: "false"}
