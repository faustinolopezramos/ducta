"""Unit tests for ducta.console.mlops_commands.

Two bugs this pins down:

1. ``_resolve_storage_path`` used to import
   ``ducta.setting.context_loader.discover_context`` — a function that does
   not exist anywhere in this codebase — so "auto-discovery" always raised
   ImportError, was silently swallowed, and every invocation without
   ``--storage-path`` fell back to ``./mlops_data`` regardless of where a
   pipeline actually wrote its tracking data.
2. ``model_promote`` collapsed every failure (bad model name, a policy
   rejection, a genuine crash) into exit code 1.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from ducta.console import mlops_commands
from ducta.console.core import ExitCode
from ducta.mlrun.exceptions import ModelNotFoundError, PromotionGateError


def _fake_context(output_path, env="dev"):
    return SimpleNamespace(
        global_config={},
        output_path=output_path,
        env=env,
        execution_mode="local",
    )


def _patch_context_discovery(ctx):
    """Patch ConfigManager/ContextInitializer so _discover_context(env)
    returns `ctx` without touching the real filesystem/cwd."""

    class FakeConfigManager:
        def __init__(self, base_path=None, require_config=False):
            pass

        def change_to_config_directory(self):
            pass

    class FakeContextInitializer:
        def __init__(self, config_manager):
            pass

        def initialize(self, env):
            return ctx

    return mock.patch.multiple(
        "ducta.console.config",
        ConfigManager=FakeConfigManager,
    ), mock.patch.multiple(
        "ducta.console.execution",
        ContextInitializer=FakeContextInitializer,
    )


class TestResolveStoragePathPrecedence:
    def test_explicit_storage_path_always_wins(self, tmp_path):
        got = mlops_commands._resolve_storage_path(str(tmp_path / "explicit"), env="dev")
        assert got == str(tmp_path / "explicit")

    def test_env_resolves_via_real_context_4_tier_fallback(self, tmp_path):
        ctx = _fake_context(str(tmp_path / "output"))
        p1, p2 = _patch_context_discovery(ctx)
        with p1, p2:
            got = mlops_commands._resolve_storage_path(None, env="dev", pipeline_name="sales.train")
        assert got == str(tmp_path / "output" / "dev" / "sales" / "train")

    def test_no_env_and_no_project_falls_back_to_default(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DUCTA_MLOPS_PATH", raising=False)
        monkeypatch.delenv("DUCTA_MLOPS_PATH", raising=False)
        got = mlops_commands._resolve_storage_path(None, env=None)
        assert got == "./mlops_data"

    def test_context_discovery_failure_falls_back_to_default(self, monkeypatch):
        monkeypatch.delenv("DUCTA_MLOPS_PATH", raising=False)
        monkeypatch.delenv("DUCTA_MLOPS_PATH", raising=False)
        # No patching of ConfigManager/ContextInitializer: with no real ducta
        # project at cwd, _discover_context must swallow the failure and
        # return None rather than raising out of _resolve_storage_path.
        got = mlops_commands._resolve_storage_path(None, env="dev")
        assert got == "./mlops_data"

    def test_env_var_used_when_no_context_and_no_global_config(self, monkeypatch):
        monkeypatch.setenv("DUCTA_MLOPS_PATH", "/from/env/var")
        got = mlops_commands._resolve_storage_path(None, env=None)
        assert got == "/from/env/var"


class TestModelPromoteExitCodes:
    def test_model_not_found_maps_to_validation_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            mlops_commands,
            "_build_registry",
            lambda storage: _RaisingRegistry(ModelNotFoundError("x")),
        )
        rc = mlops_commands.model_promote(
            "missing-model", "1", "production", str(tmp_path), env=None
        )
        assert rc == ExitCode.VALIDATION_ERROR.value

    def test_promotion_gate_error_maps_to_execution_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            mlops_commands,
            "_build_registry",
            lambda storage: _RaisingRegistry(PromotionGateError("m", 1, "not good enough")),
        )
        rc = mlops_commands.model_promote("m", "1", "production", str(tmp_path), env=None)
        assert rc == ExitCode.EXECUTION_ERROR.value

    def test_unexpected_error_maps_to_general_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            mlops_commands,
            "_build_registry",
            lambda storage: _RaisingRegistry(RuntimeError("boom")),
        )
        rc = mlops_commands.model_promote("m", "1", "production", str(tmp_path), env=None)
        assert rc == ExitCode.GENERAL_ERROR.value

    def test_invalid_stage_maps_to_validation_error(self, tmp_path):
        rc = mlops_commands.model_promote("m", "1", "not-a-stage", str(tmp_path), env=None)
        assert rc == ExitCode.VALIDATION_ERROR.value

    @pytest.mark.parametrize("version", ["1.2.0", "latest", "", "v", "3.0"])
    def test_a_semantic_version_is_a_validation_error_not_a_crash(
        self, tmp_path, monkeypatch, version
    ):
        # Registry versions are whole numbers; "1.2.0" used to die in int() and exit 1.
        monkeypatch.setattr(
            mlops_commands,
            "_build_registry",
            lambda storage: pytest.fail("the registry must not be touched"),
        )
        rc = mlops_commands.model_promote("m", version, "production", str(tmp_path), env=None)
        assert rc == ExitCode.VALIDATION_ERROR.value

    @pytest.mark.parametrize("version,expected", [("3", 3), ("v3", 3), (" V12 ", 12)])
    def test_whole_numbers_and_v_prefix_are_accepted(
        self, tmp_path, monkeypatch, version, expected
    ):
        seen = {}

        class _Registry:
            def promote_model(self, name, number, stage, **kwargs):
                seen["number"] = number

        monkeypatch.setattr(mlops_commands, "_build_registry", lambda storage: _Registry())
        rc = mlops_commands.model_promote("m", version, "staging", str(tmp_path), env=None)
        assert rc == 0 and seen["number"] == expected


class _RaisingRegistry:
    """Stand-in for ModelRegistry whose promote_model always raises `exc`."""

    def __init__(self, exc):
        self._exc = exc

    def promote_model(self, *args, **kwargs):
        raise self._exc


class TestExperimentRunsShowCompare:
    """Real tracker on a temp directory: `list` showed experiments but nothing could be
    done with a run afterwards, so two experiments could not be compared from the CLI."""

    @pytest.fixture
    def tracked(self, tmp_path):
        from ducta.mlrun.config import DEFAULT_TRACKING_PATH
        from ducta.mlrun.experiment_tracking import ExperimentTracker
        from ducta.mlrun.storage import LocalStorageBackend

        tracker = ExperimentTracker(
            storage=LocalStorageBackend(base_path=str(tmp_path)),
            tracking_path=DEFAULT_TRACKING_PATH,
        )
        exp = tracker.create_experiment("churn")
        exp_id = exp.experiment_id if hasattr(exp, "experiment_id") else exp
        run_ids = []
        for name, depth, auc in (("shallow", 3, 0.71), ("deep", 8, 0.78)):
            run = tracker.start_run(exp_id, name=name, parameters={"max_depth": depth})
            run_id = run.run_id if hasattr(run, "run_id") else run
            tracker.log_metric(run_id, "auc", auc)
            tracker.end_run(run_id)
            run_ids.append(run_id)
        return SimpleNamespace(path=str(tmp_path), exp_id=exp_id, run_ids=run_ids)

    def test_runs_lists_every_run_of_the_experiment(self, tracked, capsys):
        rc = mlops_commands.experiment_runs(tracked.exp_id, tracked.path)

        out = capsys.readouterr().out
        assert rc == 0
        # A short id per row: `show` and `compare` take it as a prefix.
        assert all(run_id[:8] in out for run_id in tracked.run_ids)

    def test_runs_json_is_machine_readable(self, tracked, capsys):
        import json

        rc = mlops_commands.experiment_runs(tracked.exp_id, tracked.path, output_format="json")

        data = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert {r["run_id"] for r in data} == set(tracked.run_ids)

    def test_runs_of_an_unknown_experiment_is_an_error_naming_the_ones_there_are(
        self, tracked, monkeypatch
    ):
        # "No runs found" for a mistyped name read as "this experiment never ran".
        seen = []
        monkeypatch.setattr(mlops_commands.logger, "error", lambda m, *a: seen.append(m))
        rc = mlops_commands.experiment_runs("nope", tracked.path)

        assert rc == 3
        assert any("No experiment 'nope'" in m for m in seen)

    def test_show_prints_parameters_and_latest_metrics(self, tracked, capsys):
        rc = mlops_commands.experiment_show(tracked.run_ids[1], tracked.path)

        out = capsys.readouterr().out
        assert rc == 0
        assert "max_depth" in out and "8" in out
        assert "auc" in out and "0.78" in out

    def test_show_accepts_a_unique_prefix(self, tracked, capsys):
        rc = mlops_commands.experiment_show(tracked.run_ids[0][:12], tracked.path)

        assert rc == 0
        assert tracked.run_ids[0] in capsys.readouterr().out

    def test_show_unknown_run_is_a_validation_error_that_names_the_path(self, tracked, caplog):
        rc = mlops_commands.experiment_show("no-such-run", tracked.path)

        assert rc == ExitCode.VALIDATION_ERROR.value

    def test_compare_puts_both_runs_side_by_side(self, tracked, capsys):
        rc = mlops_commands.experiment_compare(tracked.run_ids, tracked.path)

        out = capsys.readouterr().out
        assert rc == 0
        assert "param_max_depth" in out and "metric_auc" in out
        assert "0.71" in out and "0.78" in out

    def test_compare_json(self, tracked, capsys):
        import json

        rc = mlops_commands.experiment_compare(tracked.run_ids, tracked.path, output_format="json")

        rows = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert sorted(r["metric_auc"] for r in rows) == [0.71, 0.78]

    def test_compare_needs_two_runs(self, tracked):
        rc = mlops_commands.experiment_compare(tracked.run_ids[:1], tracked.path)

        assert rc == ExitCode.VALIDATION_ERROR.value

    def test_compare_with_an_unknown_run_is_a_validation_error(self, tracked):
        rc = mlops_commands.experiment_compare([tracked.run_ids[0], "ghost"], tracked.path)

        assert rc == ExitCode.VALIDATION_ERROR.value

    def test_compare_leaves_out_ductas_own_parameters_unless_asked(self, tracked, capsys):
        """`_environment_snapshot` and the fingerprints made rows 11,000 characters wide."""
        tracker = mlops_commands._tracker_for(tracked.path, None, None)[0]
        run = tracker.start_run(
            tracked.exp_id,
            name="snap",
            parameters={"max_depth": 4, "_environment_snapshot": "x" * 5000},
        )
        run_id = run.run_id if hasattr(run, "run_id") else run
        tracker.end_run(run_id)
        runs = [tracked.run_ids[0], run_id]

        mlops_commands.experiment_compare(runs, tracked.path)
        out = capsys.readouterr().out
        assert "_environment_snapshot" not in out
        assert max(len(line) for line in out.splitlines()) < 200

        mlops_commands.experiment_compare(runs, tracked.path, show_internal=True)
        assert "_environment_snapshot" in capsys.readouterr().out


class TestModelListShow:
    """`ducta model` only promoted and garbage-collected: the registry had no CLI view."""

    @pytest.fixture
    def registry_path(self, tmp_path):
        from ducta.mlrun.model_registry import ModelRegistry, ModelStage
        from ducta.mlrun.storage import LocalStorageBackend

        registry = ModelRegistry(
            storage=LocalStorageBackend(base_path=str(tmp_path)),
            registry_path="model_registry",
            validate_artifacts=False,
        )
        artifact = tmp_path / "m.bin"
        artifact.write_bytes(b"model")
        for auc in (0.7, 0.8):
            registry.register_model(
                name="churn",
                artifact_path=str(artifact),
                artifact_type="pickle",
                framework="sklearn",
                metrics={"val_auc": auc},
                hyperparameters={"max_depth": 3},
            )
        registry.promote_model("churn", 2, ModelStage.PRODUCTION)
        return str(tmp_path)

    def test_list_shows_every_version_and_which_serves(self, registry_path, capsys):
        assert mlops_commands.model_list(registry_path) == 0
        out = capsys.readouterr().out
        assert "churn" in out and "v2" in out and "v1" in out
        assert "<- production" in [line for line in out.splitlines() if "v2" in line][0]

    def test_show_the_newest_or_one_version(self, registry_path, capsys):
        assert mlops_commands.model_show("churn", None, registry_path) == 0
        assert "churn v2" in capsys.readouterr().out
        assert mlops_commands.model_show("churn", "v1", registry_path) == 0
        out = capsys.readouterr().out
        assert "churn v1" in out and "val_auc: 0.7" in out and "max_depth: 3" in out

    def test_an_unknown_model_or_version_is_a_validation_error(self, registry_path):
        assert (
            mlops_commands.model_show("ghost", None, registry_path)
            == ExitCode.VALIDATION_ERROR.value
        )
        assert (
            mlops_commands.model_show("churn", "9", registry_path)
            == ExitCode.VALIDATION_ERROR.value
        )
        assert (
            mlops_commands.model_show("churn", "1.2.0", registry_path)
            == ExitCode.VALIDATION_ERROR.value
        )


class TestExperimentCliWiring:
    """The parser and the dispatcher know the three new subcommands."""

    @pytest.mark.parametrize(
        "argv",
        [
            ["experiment", "runs", "exp1", "--status", "completed", "--output-format", "json"],
            ["experiment", "show", "abc123"],
            ["experiment", "compare", "a", "b", "--output-format", "json"],
        ],
    )
    def test_parser_accepts(self, argv):
        from ducta.console.parser import UnifiedArgumentParser

        args = UnifiedArgumentParser.create().parse_args(argv)

        assert args.experiment_command == argv[1]

    def test_dispatch_routes_compare(self, monkeypatch):
        from ducta.console.cli import UnifiedCLI
        from ducta.console.parser import UnifiedArgumentParser

        seen = {}

        def fake_compare(run_ids, storage_path, **kwargs):
            seen.update(run_ids=run_ids, storage_path=storage_path, **kwargs)
            return 0

        monkeypatch.setattr(mlops_commands, "experiment_compare", fake_compare)
        args = UnifiedArgumentParser.create().parse_args(
            ["experiment", "compare", "a", "b", "--storage-path", "/x", "--output-format", "json"]
        )

        rc = UnifiedCLI()._handle_experiment_command(args)

        assert rc == 0
        assert seen["run_ids"] == ["a", "b"] and seen["output_format"] == "json"


class TestPromotionGateFailsClosed:
    """Regression: without --env the policy was never read, and any failure to
    read it became "no policy" — a Production promotion then skipped the gate
    without a word."""

    def _registry(self, monkeypatch):
        seen = {}

        class _Registry:
            def promote_model(self, name, number, stage, policy=None, force=False):
                seen["policy"] = policy

        monkeypatch.setattr(mlops_commands, "_build_registry", lambda storage: _Registry())
        return seen

    def test_without_env_the_base_projects_policy_applies(self, tmp_path, monkeypatch):
        seen = self._registry(monkeypatch)
        asked = []

        def fake_settings(env):
            asked.append(env)
            return {"promotion_policy": {"metric": "val_f1", "min_delta": 0.01}}

        monkeypatch.setattr(mlops_commands, "_project_mlops_settings", fake_settings)
        rc = mlops_commands.model_promote("m", "1", "production", str(tmp_path), env=None)
        assert rc == ExitCode.SUCCESS.value
        assert asked == [None]
        assert seen["policy"].metric == "val_f1"

    @pytest.mark.parametrize(
        "settings",
        [
            {"promotion_policy": {"min_delta": 0.01}},  # no metric
            {"promotion_policy": "val_f1"},  # not a mapping
        ],
    )
    def test_an_unreadable_policy_refuses_production(self, tmp_path, monkeypatch, settings):
        seen = self._registry(monkeypatch)
        monkeypatch.setattr(mlops_commands, "_project_mlops_settings", lambda env: settings)
        rc = mlops_commands.model_promote("m", "1", "production", str(tmp_path), env="prod")
        assert rc == ExitCode.CONFIGURATION_ERROR.value
        assert "policy" not in seen

    def test_a_project_that_does_not_load_refuses_production(self, tmp_path, monkeypatch):
        seen = self._registry(monkeypatch)

        def broken(env):
            raise mlops_commands.PolicyUnavailable("the project does not load: boom")

        monkeypatch.setattr(mlops_commands, "_project_mlops_settings", broken)
        rc = mlops_commands.model_promote("m", "1", "production", str(tmp_path), env="prod")
        assert rc == ExitCode.CONFIGURATION_ERROR.value
        assert "policy" not in seen
        # --force is the conscious way through.
        rc = mlops_commands.model_promote(
            "m", "1", "production", str(tmp_path), env="prod", force=True
        )
        assert rc == ExitCode.SUCCESS.value

    def test_staging_never_needs_the_policy(self, tmp_path, monkeypatch):
        self._registry(monkeypatch)

        def broken(env):
            raise AssertionError("the policy guards Production only")

        monkeypatch.setattr(mlops_commands, "_project_mlops_settings", broken)
        rc = mlops_commands.model_promote("m", "1", "staging", str(tmp_path), env=None)
        assert rc == ExitCode.SUCCESS.value

    def test_no_project_means_no_policy(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert mlops_commands._project_mlops_settings(None) is None
        assert mlops_commands._resolve_promotion_policy(None) is None


class TestModelGcHonorsProjectRetention:
    """Regression: the CLI read retention only from environment variables; the
    API applied settings.mlops.gc. A project keeping models for a year lost them
    after the 90-day default the first time someone ran `ducta model gc`."""

    def _capture_gc(self, monkeypatch):
        seen = {}

        class _GC:
            def __init__(
                self,
                storage_path,
                max_versions_per_model,
                model_retention_days,
                certificate_dir=None,
                pinned=None,
            ):
                # certificate_dir: where the GC finds the runs a version served (2026-11-11);
                # pinned: the versions a pipeline names, kept (2026-12-09).
                seen.update(max_versions=max_versions_per_model, days=model_retention_days)

            def run(self, dry_run=False):
                seen["ran"] = True
                return {}

        monkeypatch.setattr("ducta.mlrun.gc.ModelGarbageCollector", _GC)
        return seen

    def test_project_retention_applies(self, tmp_path, monkeypatch):
        seen = self._capture_gc(monkeypatch)
        monkeypatch.setattr(
            mlops_commands,
            "_project_mlops_settings",
            lambda env: {"gc": {"model_retention_days": 365, "max_versions_per_model": 5}},
        )
        assert mlops_commands.model_gc(str(tmp_path)) == ExitCode.SUCCESS.value
        assert seen == {"max_versions": 5, "days": 365, "ran": True}

    def test_unreadable_settings_delete_nothing(self, tmp_path, monkeypatch):
        seen = self._capture_gc(monkeypatch)

        def broken(env):
            raise mlops_commands.PolicyUnavailable("the project does not load: boom")

        monkeypatch.setattr(mlops_commands, "_project_mlops_settings", broken)
        rc = mlops_commands.model_gc(str(tmp_path), dry_run=False)
        assert rc == ExitCode.CONFIGURATION_ERROR.value
        assert "ran" not in seen


class TestMainMetric:
    """``model list`` judges a version by its first ``val_*`` in the order logged."""

    def test_first_validation_metric_as_logged_not_by_name(self):
        metrics = {"val_pr_auc": 0.79, "test_pr_auc": 0.8, "val_fraud_cases": 57}
        assert mlops_commands._main_metric(metrics) == ("val_pr_auc", 0.79)

    def test_without_validation_metrics_the_first_number(self):
        assert mlops_commands._main_metric({"note": "x", "rmse": 1.5, "mae": 1.0}) == ("rmse", 1.5)

    def test_no_numbers_no_metric(self):
        assert mlops_commands._main_metric({"note": "x"}) is None
