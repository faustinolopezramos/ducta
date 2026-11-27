"""What a business rule's result means, and bad sanity inputs.

Regressions for the 2026-11-12 review of ducta.check: one test per finding.

Each test failed on the code before the fix (see the review's reproduction scripts).
"""

import pandas as pd
import pytest

from ducta.check import SanityPhaseRunner
from ducta.check.checks.business import BusinessRulesCheck
from ducta.check.core import DFAdapter, QualityConfigError
from tests.check.engine_support import _config


def test_a_python_rule_that_returns_a_number_is_a_rule_error():
    df = pd.DataFrame({"name": ["", "", "abc"]})
    cfg = _config(rule_type="python", rules=["lambda row: len(row['name'])"])
    result = BusinessRulesCheck().run(df, cfg, DFAdapter(df), None)
    assert not result.passed
    assert "must return True or False" in next(iter(result.details["rule_errors"].values()))


def test_a_boolean_python_rule_still_counts_violations():
    df = pd.DataFrame({"name": ["", "", "abc"]})
    cfg = _config(rule_type="python", rules=["lambda row: len(row['name']) > 0"])
    result = BusinessRulesCheck().run(df, cfg, DFAdapter(df), None)
    assert result.details["total_violations"] == 2


@pytest.mark.parametrize("index", [2, -1, "0"])
def test_sanity_input_index_out_of_range_is_a_config_error(index):
    dfs = [pd.DataFrame({"x": [1]}), pd.DataFrame({"x": []})]
    node = {"sanity_checks": {"input_index": index, "checks": {"empty_dataset": {}}}}
    with pytest.raises(QualityConfigError, match="input_index"):
        SanityPhaseRunner(fail_fast=False).run_node_checks(dfs, node, "n")
