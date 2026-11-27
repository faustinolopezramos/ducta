"""Helpers shared by the tests that came from one module: test_baseline_and_history.py, test_gate_fails_closed.py, test_null_handling.py, test_output_manager_cloud.py, test_rule_results.py."""


def _config(**params):
    return type("CheckConfig", (), params)()
