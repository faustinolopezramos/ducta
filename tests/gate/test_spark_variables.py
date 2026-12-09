"""Text Spark parses may not carry a ``${...}``: Spark replaces it with an environment
variable or a session setting, which put secrets of the process into the data."""

from __future__ import annotations

import pytest

from ducta.core.stages import StageError, compile_stages, validate_stages
from ducta.gate.base import BaseIO
from ducta.gate.exceptions import ConfigurationError
from ducta.gate.sql import checked_predicate, spark_variable_problem, validate_predicate

#: Every spelling Spark substitutes.
SUBSTITUTED = ["${env:DUCTA_CERTIFICATE_KEY}", "${system:user.home}", "${spark.some.conf}"]


@pytest.mark.parametrize("variable", SUBSTITUTED)
def test_a_rule_with_a_variable_is_refused(variable):
    with pytest.raises(ValueError, match="replaced by Spark"):
        validate_predicate(f"a = '{variable}'")
    with pytest.raises(ConfigurationError, match="partition_filter"):
        checked_predicate(f"a = '{variable}'", "partition_filter")


@pytest.mark.parametrize("variable", SUBSTITUTED)
def test_a_query_with_a_variable_is_refused(variable):
    with pytest.raises(ConfigurationError, match="replaced by Spark"):
        BaseIO.sanitize_sql_query(f"SELECT '{variable}' AS x")


@pytest.mark.parametrize(
    "step",
    [
        {"derive": {"leak": "'${env:X}'"}},
        {"filter": "a = '${env:X}'"},
        {"fill_nulls": {"a": "${env:X}"}},
    ],
)
def test_a_step_with_a_variable_is_refused_and_named(step):
    with pytest.raises(StageError, match="step 1: .*replaced by Spark"):
        compile_stages([step], {"t": ["a"]})
    assert validate_stages([step], {"t": ["a"]}), "`ducta check` must refuse it too"


@pytest.mark.parametrize("text", ["a = '$'", "a = '${'", "a = '{x}'", "a RLIKE 'x{2}$'", "a = $1"])
def test_text_spark_leaves_alone_is_accepted(text):
    assert spark_variable_problem(text) is None


def test_ducta_check_reports_a_step_with_a_variable():
    from ducta.core.preflight import PreflightReport, _check_node_function

    report = PreflightReport(pipeline_name="p")
    node = {"stages": [{"derive": {"leak": "'${env:X}'"}}]}
    _check_node_function(report, None, "n", node, requires_dates=False)
    assert len(report.errors) == 1 and "step 1" in report.errors[0]
