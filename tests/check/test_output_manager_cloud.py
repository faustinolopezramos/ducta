"""The quality output manager keeps a cloud path's scheme.

Regressions for the 2026-11-12 review of ducta.check: one test per finding.

Each test failed on the code before the fix (see the review's reproduction scripts).
"""

import types

from ducta.check.output_manager import QualityOutputManager


def test_output_manager_keeps_the_cloud_scheme():
    manager = QualityOutputManager(types.SimpleNamespace(global_config={}, spark=None))
    path = manager._resolve_output_path("s3://bucket/q", "orders", "r1", "data_quality", "p")
    assert path == "s3://bucket/q/_export/data_quality/p/orders/r1"
    assert manager.summary_path("s3://bucket/q", "p", "r1") == "s3://bucket/q/global_summary/p/r1"
