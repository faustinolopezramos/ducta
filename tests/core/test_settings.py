"""CoreSettings: one resolution point for everything ducta.core reads.

These cover the defects the scattered-`getattr` shape kept producing: a key read
with different defaults in different places, a boolean-looking string silently
evaluating true, a timeout clamped in one path but not another, and an
environment name derived by three subtly different precedence orders.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest

from ducta.core.settings import (
    DEFAULT_EXECUTION_TIMEOUT_SECONDS,
    DEFAULT_MAX_PARALLEL_NODES,
    DEFAULT_NODE_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    CoreSettings,
    clamp_timeout,
    coerce_bool,
    coerce_int,
)


def _ctx(global_config=None, **attrs):
    return SimpleNamespace(global_config=global_config or {}, **attrs)


class TestCoerceBool:
    @pytest.mark.parametrize("raw", ["true", "TRUE", " yes ", "on", "1", True, 1])
    def test_truthy_spellings(self, raw):
        assert coerce_bool("k", raw, default=False) is True

    @pytest.mark.parametrize("raw", ["false", "FALSE", " no ", "off", "0", "", False, 0])
    def test_falsy_spellings(self, raw):
        assert coerce_bool("k", raw, default=True) is False

    def test_the_string_false_is_not_true(self):
        # bool("false") is True in Python — the exact way a disabled feature
        # stayed enabled with no warning.
        assert coerce_bool("k", "false", default=True) is False

    def test_unrecognized_value_falls_back_to_default(self):
        assert coerce_bool("k", "maybe", default=True) is True
        assert coerce_bool("k", "maybe", default=False) is False

    def test_none_uses_the_default(self):
        assert coerce_bool("k", None, default=True) is True


class TestCoerceInt:
    def test_numeric_strings_are_accepted(self):
        assert coerce_int("k", "8", default=4) == 8

    def test_garbage_falls_back_to_default(self):
        assert coerce_int("k", "eight", default=4) == 4

    def test_none_uses_the_default(self):
        assert coerce_int("k", None, default=4) == 4

    def test_below_minimum_is_raised_to_the_minimum(self):
        assert coerce_int("k", 0, default=4, minimum=1) == 1
        assert coerce_int("k", -5, default=4, minimum=1) == 1


class TestClampTimeout:
    def test_values_within_the_ceiling_pass_through(self):
        assert clamp_timeout("k", 3600) == 3600

    def test_values_above_the_ceiling_are_clamped(self):
        assert clamp_timeout("k", 999_999_999) == MAX_TIMEOUT_SECONDS


class TestDefaults:
    def test_empty_config_yields_documented_defaults(self):
        s = CoreSettings.from_context(_ctx())

        assert s.max_parallel_nodes == DEFAULT_MAX_PARALLEL_NODES
        assert s.execution_timeout_seconds == DEFAULT_EXECUTION_TIMEOUT_SECONDS
        assert s.node_timeout_seconds == DEFAULT_NODE_TIMEOUT_SECONDS
        assert s.preflight_enabled is True
        assert s.strict_module_import is True
        assert s.mlops_enabled is True
        assert s.mlops_required is False
        assert s.enable_run_certificate is True

    def test_missing_context_attributes_do_not_raise(self):
        assert CoreSettings.from_context(object()).max_parallel_nodes == DEFAULT_MAX_PARALLEL_NODES

    def test_a_bare_settings_dict_is_accepted(self):
        s = CoreSettings.from_context({"max_parallel_nodes": 9})
        assert s.max_parallel_nodes == 9


class TestTimeoutClamping:
    def test_both_timeouts_share_one_ceiling(self):
        # These used to be clamped by two independent literals, one of them
        # copied into NodeExecutor "to avoid a circular import".
        s = CoreSettings.from_context(
            _ctx({"execution_timeout_seconds": 10**9, "node_timeout_seconds": 10**9})
        )

        assert s.execution_timeout_seconds == MAX_TIMEOUT_SECONDS
        assert s.node_timeout_seconds == MAX_TIMEOUT_SECONDS


class TestEnvResolution:
    def test_context_env_wins(self):
        s = CoreSettings.from_context(_ctx({"env": "from_gs"}, env="from_ctx"))
        assert s.env == "from_ctx"

    def test_falls_back_to_global_config_env(self):
        assert CoreSettings.from_context(_ctx({"env": "dev"})).env == "dev"

    def test_falls_back_to_environment_key(self):
        assert CoreSettings.from_context(_ctx({"environment": "prod"})).env == "prod"

    def test_env_key_beats_environment_key(self):
        s = CoreSettings.from_context(_ctx({"env": "dev", "environment": "prod"}))
        assert s.env == "dev"

    def test_absent_everywhere_is_none(self):
        assert CoreSettings.from_context(_ctx()).env is None

    def test_blank_values_are_treated_as_absent(self):
        s = CoreSettings.from_context(_ctx({"env": "   ", "environment": "prod"}))
        assert s.env == "prod"


class TestNestedSections:
    def test_mlflow_enabled_reads_the_nested_section(self):
        assert CoreSettings.from_context(_ctx({"mlflow": {"enabled": True}})).mlflow_enabled is True

    def test_nested_mlops_enabled_overrides_the_flat_flag(self):
        s = CoreSettings.from_context(_ctx({"mlops_enabled": True, "mlops": {"enabled": False}}))
        assert s.mlops_enabled is False

    def test_flat_flag_applies_when_the_nested_one_is_absent(self):
        s = CoreSettings.from_context(_ctx({"mlops_enabled": False, "mlops": {}}))
        assert s.mlops_enabled is False

    def test_chain_section_is_read(self):
        s = CoreSettings.from_context(
            _ctx({"chain": {"reuse_materialized": True, "staleness_check": "yes"}})
        )
        assert s.chain_reuse_materialized is True
        assert s.chain_staleness_check is True

    def test_malformed_section_degrades_to_empty(self):
        s = CoreSettings.from_context(_ctx({"quality": "not-a-mapping"}))
        assert s.quality == {}


class TestStrictModuleImport:
    def test_context_attribute_overrides_the_setting(self):
        s = CoreSettings.from_context(
            _ctx({"strict_module_import": True}, strict_module_import=False)
        )
        assert s.strict_module_import is False

    def test_setting_applies_when_no_attribute_is_present(self):
        assert (
            CoreSettings.from_context(_ctx({"strict_module_import": False})).strict_module_import
            is False
        )


class TestImmutability:
    def test_settings_cannot_be_mutated_mid_run(self):
        s = CoreSettings.from_context(_ctx())
        with pytest.raises(FrozenInstanceError):
            s.max_parallel_nodes = 99

    def test_to_dict_round_trips_every_field(self):
        s = CoreSettings.from_context(_ctx({"max_parallel_nodes": 7}))
        assert s.to_dict()["max_parallel_nodes"] == 7


class TestSchemaDefaultsDoNotDrift:
    """Regression: a Pydantic default silently overrode the engine's default.

    ``Context._validate_all_configs_with_pydantic`` replaces ``global_config``
    with ``ConfigSchema.to_dicts()``, whose ``model_dump(exclude_none=True)``
    drops ``None`` but *not* ``False``. So a schema field defaulting to ``False``
    is materialized into the dict that ``CoreSettings.from_context`` then reads
    as an explicit user choice. ``chain.staleness_check`` defaulted to ``True``
    in the engine and ``False`` in the schema, which meant every project that
    wrote a ``chain:`` block to turn reuse *on* lost the freshness check that
    keeps reuse honest — the exact class of defect ``core/settings.py``'s module
    docstring was written to end ("the same key read with *different* defaults
    in different places").
    """

    @staticmethod
    def _dumped_global_config(**chain):
        from ducta.setting.schemas import GlobalConfigSchema

        return GlobalConfigSchema(input_path="data", output_path="data", chain=chain).model_dump(
            exclude_none=True
        )

    def test_a_chain_block_does_not_silently_disable_the_staleness_check(self):
        dumped = self._dumped_global_config(reuse_materialized=True)

        assert CoreSettings.from_context(dumped).chain_staleness_check is True

    def test_an_explicit_false_is_still_honoured(self):
        dumped = self._dumped_global_config(reuse_materialized=True, staleness_check=False)

        assert CoreSettings.from_context(dumped).chain_staleness_check is False

    def test_every_chain_field_agrees_between_the_schema_and_the_engine(self):
        # Field-by-field rather than one assertion per key, so a field added to
        # ChainReuseConfig later is covered the day it appears.
        from ducta.core.settings import DEFAULT_CHAIN_STATE_DIR
        from ducta.setting.schemas import ChainReuseConfig

        engine = CoreSettings.from_context({})
        for name, field in ChainReuseConfig.model_fields.items():
            if name == "state_dir":
                # A path *template* (${output_path}/${environment}/...), not a
                # plain value: the schema default and CoreSettings'
                # DEFAULT_CHAIN_STATE_DIR constant must agree on that raw
                # template, since both feed CoreSettings._resolve_scoped_dir.
                # `engine.chain_state_dir` is that template already
                # interpolated and environment-scoped, so it is never equal to
                # the literal default string — comparing it here would be
                # asserting the wrong thing.
                assert field.default == DEFAULT_CHAIN_STATE_DIR, (
                    f"ChainReuseConfig.state_dir defaults to {field.default!r} but "
                    f"CoreSettings.DEFAULT_CHAIN_STATE_DIR is {DEFAULT_CHAIN_STATE_DIR!r}. "
                    "A project's config is validated through the schema, so these "
                    "must agree or a project relying on the engine's default would "
                    "silently get a different one once its config round-trips "
                    "through GlobalConfigSchema.model_dump()."
                )
                continue
            engine_value = getattr(engine, f"chain_{name}")
            assert field.default == engine_value, (
                f"ChainReuseConfig.{name} defaults to {field.default!r} but "
                f"CoreSettings.chain_{name} resolves to {engine_value!r}. The schema "
                f"default wins at runtime, so these must agree."
            )

    def test_run_certificate_dir_template_agrees_between_the_schema_and_the_engine(self):
        # Same reasoning as ChainReuseConfig.state_dir above: both hold the raw
        # ${output_path}/${environment}/... template, not a resolved path.
        from ducta.core.settings import DEFAULT_CERTIFICATE_DIR
        from ducta.setting.schemas import GlobalConfigSchema

        schema_default = GlobalConfigSchema.model_fields["run_certificate_dir"].default
        assert schema_default == DEFAULT_CERTIFICATE_DIR, (
            f"GlobalConfigSchema.run_certificate_dir defaults to {schema_default!r} but "
            f"CoreSettings.DEFAULT_CERTIFICATE_DIR is {DEFAULT_CERTIFICATE_DIR!r}. A "
            "project's config is validated through the schema, so these must agree."
        )
