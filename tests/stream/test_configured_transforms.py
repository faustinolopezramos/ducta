"""``settings.streaming_transform_modules`` is registered by the engine itself.

It used to be read only by ``ducta stream plan`` (and by ducta-server before it started a
stream): ``ducta stream run`` then failed with "Transformation ... not registered" on a
project the plan had called ready.
"""

from __future__ import annotations

import pytest

from ducta.stream.context_utils import configured_transform_modules
from ducta.stream.exceptions import StreamingConfigurationError
from ducta.stream.query_manager import StreamingQueryManager


@pytest.fixture
def transforms_module(tmp_path, monkeypatch):
    package = tmp_path / "cfgtf_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "transforms.py").write_text(
        "def register_transforms(registry):\n"
        "    registry.register('keep_all', lambda df, **kw: df)\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    return "cfgtf_pkg.transforms"


class TestConfiguredModules:
    def test_a_single_module_or_a_list(self):
        assert configured_transform_modules(
            {"global_config": {"streaming_transform_modules": "a.b"}}
        ) == ["a.b"]
        assert configured_transform_modules(
            {"global_config": {"streaming_transform_modules": ["a", "b"]}}
        ) == ["a", "b"]
        assert configured_transform_modules({"global_config": {}}) == []


class TestLookupRegistersTheSetting:
    def test_a_transform_registered_only_by_the_setting_is_found(
        self, obj_context, transforms_module
    ):
        obj_context.global_config["streaming_transform_modules"] = [transforms_module]
        manager = StreamingQueryManager(obj_context)

        transform = manager._get_transform_function({"key": "keep_all"})

        assert transform("df") == "df"

    def test_a_module_that_cannot_be_imported_is_named_in_the_error(self, obj_context):
        obj_context.global_config["streaming_transform_modules"] = ["no_such_pkg.transforms"]
        manager = StreamingQueryManager(obj_context)

        with pytest.raises(StreamingConfigurationError, match="no_such_pkg.transforms"):
            manager._get_transform_function({"key": "keep_all"})
