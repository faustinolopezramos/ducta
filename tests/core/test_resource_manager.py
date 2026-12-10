"""Unit tests for ducta.core.resource_manager.ResourceManager."""

from __future__ import annotations

import threading
import time

import pytest

from ducta.core.resource_manager import ResourceManager, ResourceType


@pytest.fixture
def manager():
    # ResourceManager is a process-wide singleton; reset it so each test
    # starts from a clean slate instead of accumulating state across tests.
    ResourceManager._instance = None
    mgr = ResourceManager()
    yield mgr
    ResourceManager._instance = None


class TestCleanupContextLockScope:
    def test_cleanup_does_not_hold_the_lock_during_the_callback(self, manager):
        release_event = threading.Event()

        def slow_cleanup(_resource):
            release_event.wait(timeout=2.0)

        manager.register(object(), "generic", "node1", cleanup_callback=slow_cleanup)

        other_registered = threading.Event()

        def register_from_another_thread():
            manager.register(object(), "generic", "node2")
            other_registered.set()

        t = threading.Thread(target=manager.cleanup_context, args=("node1",))
        t.start()
        time.sleep(0.05)  # let cleanup_context enter the slow callback

        register_thread = threading.Thread(target=register_from_another_thread)
        register_thread.start()
        register_thread.join(timeout=1.0)

        # A concurrent register() for a different context must not be blocked
        # behind node1's slow cleanup callback.
        assert other_registered.is_set() is True

        release_event.set()
        t.join(timeout=2.0)

    def test_all_resources_are_cleaned_up(self, manager):
        cleaned = []
        manager.register("a", "generic", "node1", cleanup_callback=lambda r: cleaned.append(r))
        manager.register("b", "generic", "node1", cleanup_callback=lambda r: cleaned.append(r))

        manager.cleanup_context("node1")

        assert cleaned == ["b", "a"]  # reverse registration order

    def test_failed_cleanup_is_logged_not_silently_dropped(self, manager, monkeypatch):
        import ducta.core.resource_manager as rm_module

        errors = []
        monkeypatch.setattr(rm_module.logger, "error", lambda *a, **k: errors.append((a, k)))

        def raising_cleanup(_resource):
            raise RuntimeError("cleanup boom")

        manager.register("a", "generic", "node1", cleanup_callback=raising_cleanup)
        manager.cleanup_context("node1")

        # ManagedResource.cleanup() catches the exception and returns False;
        # ResourceManager.cleanup_context must itself log an error for that
        # False return, not silently drop it (on top of ManagedResource's own
        # internal error log for the exception).
        assert len(errors) >= 1

    def test_context_with_no_resources_is_a_no_op(self, manager):
        manager.cleanup_context("does-not-exist")  # must not raise


class _Closable:
    def __init__(self, *methods):
        self.calls = []
        for name in methods:
            setattr(self, name, lambda *a, _n=name, **k: self.calls.append(_n))


class TestDefaultCleanup:
    """A resource registered without a callback is released according to its type."""

    def test_a_temp_file_is_deleted(self, manager, tmp_path):
        path = tmp_path / "scratch.csv"
        path.write_text("x")
        manager.register(str(path), ResourceType.TEMP_FILE, "node")
        manager.cleanup_context("node")
        assert not path.exists()

    def test_a_temp_dir_given_in_metadata_is_deleted(self, manager, tmp_path):
        folder = tmp_path / "scratch"
        (folder / "part").mkdir(parents=True)
        manager.register(object(), ResourceType.TEMP_DIR, "node", metadata={"path": str(folder)})
        manager.cleanup_context("node")
        assert not folder.exists()

    def test_a_temp_file_with_no_path_is_left_alone(self, manager):
        managed = manager.register(object(), ResourceType.TEMP_FILE, "node")
        manager.cleanup_context("node")
        assert managed.cleaned_up

    @pytest.mark.parametrize(
        "resource_type, methods, expected",
        [
            (ResourceType.CONNECTION, ("disconnect",), ["disconnect"]),
            (ResourceType.FILE_HANDLE, ("close",), ["close"]),
            (ResourceType.GPU_RESOURCE, ("clear",), ["clear"]),
            (ResourceType.SPARK_DF, ("unpersist",), ["unpersist"]),
            (ResourceType.THREAD_POOL, ("shutdown",), ["shutdown"]),
        ],
    )
    def test_each_type_is_released_its_way(self, manager, resource_type, methods, expected):
        resource = _Closable(*methods)
        manager.register(resource, resource_type, "node")
        manager.cleanup_context("node")
        assert resource.calls == expected

    def test_a_resource_is_cleaned_only_once(self, manager):
        calls = []
        managed = manager.register("r", "generic", None, cleanup_callback=calls.append)
        assert managed.cleanup() and managed.cleanup()
        assert calls == ["r"]


class TestCleanupAll:
    def test_contexts_and_globals_are_all_released_even_when_one_fails(self, manager):
        released = []

        def fail(_r):
            raise RuntimeError("stuck")

        manager.register("ctx", "generic", "node", cleanup_callback=released.append)
        manager.register("bad", "generic", None, cleanup_callback=fail)
        manager.register("global", "generic", None, cleanup_callback=released.append)

        manager.cleanup_all()

        assert sorted(released) == ["ctx", "global"]
        manager.cleanup_all()  # nothing left: a no-op
        assert sorted(released) == ["ctx", "global"]


class TestDetectResourceType:
    def test_a_pandas_frame(self, manager):
        import pandas as pd

        assert manager.detect_resource_type(pd.DataFrame()) == ResourceType.PANDAS_DF

    @pytest.mark.parametrize(
        "methods, expected",
        [
            (("unpersist", "rdd"), ResourceType.SPARK_DF),
            (("device", "reset"), ResourceType.GPU_RESOURCE),
            (("cursor",), ResourceType.CONNECTION),
            (("read", "close"), ResourceType.FILE_HANDLE),
        ],
    )
    def test_objects_by_what_they_can_do(self, manager, methods, expected):
        assert manager.detect_resource_type(_Closable(*methods)) == expected

    def test_an_existing_path_is_a_temp_file_and_a_missing_one_is_generic(self, manager, tmp_path):
        path = tmp_path / "f.txt"
        path.write_text("x")
        assert manager.detect_resource_type(path) == ResourceType.TEMP_FILE
        assert manager.detect_resource_type(str(tmp_path / "nope")) == ResourceType.GENERIC
