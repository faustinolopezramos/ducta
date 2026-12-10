"""Code fingerprints hash the source a run executes, not its path or timestamp."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from loguru import logger

from ducta.core.errors import PipelineExecutionError
from ducta.core.execution.runner import NodeExecutor
from ducta.core.ledger import RunLedger, ledger_for
from ducta.gate.exceptions import MissingDependencyError
from ducta.setting.dependency_inference import extract_input_keys


class TestCodeFingerprintHashesContent:
    """`_code_fingerprint` returned the newest mtime among a pipeline's modules.

    An mtime is a property of the filesystem, not of the code: it does not
    survive a clone or a container rebuild (so reuse never fires), and anything
    that restores timestamps — `rsync -t`, `tar -p`, a restored backup — can put
    *different* code on disk under a timestamp the marker still recognises,
    which reuses outputs the code on disk would not produce.
    """

    @staticmethod
    def _fingerprint(tmp_path, module_name: str, source: str, mtime: float):
        import importlib
        import os
        import sys
        from contextlib import contextmanager

        from ducta.core.executors.facade import PipelineExecutor

        tmp_path.mkdir(parents=True, exist_ok=True)
        module = tmp_path / f"{module_name}.py"
        module.write_text(source)
        os.utime(module, (mtime, mtime))

        @contextmanager
        def temporary_sys_path(paths):
            sys.path[:0] = [str(p) for p in paths]
            importlib.invalidate_caches()
            try:
                yield
            finally:
                for p in paths:
                    sys.path.remove(str(p))

        loader = MagicMock()
        loader._gather_search_paths.return_value = [tmp_path]
        loader.secure_importer.temporary_sys_path = temporary_sys_path

        batch = MagicMock()
        batch.get_pipeline_config.return_value = {"nodes": ["n"]}
        batch.node_executor._function_loader = loader

        executor = object.__new__(PipelineExecutor)
        executor.context = type("Ctx", (), {"nodes_config": {"n": {"module": module_name}}})()
        # Seed the lazy property's backing field rather than replacing the
        # property: patching it on the class would leak into every later test.
        executor._batch_executor = batch
        return executor._code_fingerprint("p")

    def test_identical_source_under_different_mtimes_is_the_same_fingerprint(self, tmp_path):
        a = self._fingerprint(tmp_path / "a", "same_src", "def f():\n    return 1\n", 1_000_000.0)
        b = self._fingerprint(tmp_path / "b", "same_src", "def f():\n    return 1\n", 2_000_000.0)
        assert a is not None and a == b
        assert a.startswith("sha256:")

    def test_changed_source_under_the_same_mtime_is_a_different_fingerprint(self, tmp_path):
        """The case an mtime marker misses: restored timestamps, different code."""
        a = self._fingerprint(tmp_path / "a", "diff_src", "def f():\n    return 1\n", 1_000_000.0)
        b = self._fingerprint(tmp_path / "b", "diff_src", "def f():\n    return 2\n", 1_000_000.0)
        assert a is not None and a != b

    def test_a_marker_from_the_old_mtime_scheme_no_longer_matches(self):
        """Fails closed: one recomputation beats one unnoticed stale result."""
        from ducta.core.executors.facade import PipelineExecutor
        from ducta.core.settings import CoreSettings

        executor = object.__new__(PipelineExecutor)
        executor.settings = CoreSettings()
        executor._config_fingerprint = lambda: "cfg-1"
        executor._code_fingerprint = lambda _p: "sha256:abc"
        state = {"config_fingerprint": "cfg-1", "code_fingerprint": "mtime:1700000000.000000"}

        assert executor._provenance_still_matches("bronze", state) is False
