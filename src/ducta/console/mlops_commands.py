"""
Copyright (C) 2024-2026 Faustino Lopez Ramos

This file is part of ducta.

Licensed under the Apache License, Version 2.0 (the "License"); you may not
use this file except in compliance with the License. You may obtain a copy
of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
License for the specific language governing permissions and limitations
under the License.

SPDX-License-Identifier: Apache-2.0
"""

import json
from typing import Any, Dict, List, Optional

from loguru import logger  # type: ignore

from ducta.console.core import ExitCode
from ducta.mlrun.config import DEFAULT_REGISTRY_PATH, DEFAULT_STORAGE_PATH, DEFAULT_TRACKING_PATH
from ducta.mlrun.exceptions import (
    ExperimentNotFoundError,
    ModelNotFoundError,
    PromotionGateError,
    RunNotFoundError,
)
from ducta.mlrun.experiment_tracking import ExperimentTracker, RunStatus
from ducta.mlrun.model_registry import ModelRegistry, ModelStage, PromotionPolicy
from ducta.mlrun.storage import LocalStorageBackend


def _discover_context(env: Optional[str]) -> Optional[Any]:
    """Build a real project ``Context`` for ``env``, reusing the same
    ``ConfigManager`` + ``ContextInitializer`` path ``quality`` already uses
    (``console/commands/quality_cmds.py:_resolve_storage_from_env``) — the
    resolver the runtime itself uses, instead of a CLI-only heuristic.
    """
    if not env:
        return None
    try:
        from ducta.console.config import ConfigManager
        from ducta.console.execution import ContextInitializer

        config_manager = ConfigManager(base_path=None, require_config=False)
        config_manager.change_to_config_directory()
        return ContextInitializer(config_manager).initialize(env)
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.debug(f"Context discovery failed for env='{env}': {e}")
        return None


def _global_config_of(context: Optional[Any]) -> Dict[str, Any]:
    """Best-effort ``global_config`` dict from a (possibly ``None``) Context."""
    if context is None:
        return {}
    gs = getattr(context, "global_config", {})
    return gs if isinstance(gs, dict) else {}


def _resolve_storage_path(
    provided_path: Optional[str],
    env: Optional[str] = None,
    pipeline_name: Optional[str] = None,
) -> str:
    """Resolve storage path."""
    if provided_path:
        return provided_path

    context = _discover_context(env)
    if context is not None:
        from ducta.mlrun.config import StorageBackendFactory

        resolved = StorageBackendFactory.resolve_mlops_path(context, pipeline_name=pipeline_name)
        if resolved:
            return resolved

    gs = _global_config_of(context)
    mlops_cfg = gs.get("mlops") or {}
    heuristic = mlops_cfg.get("storage_path") or gs.get("mlops_storage_path")
    if heuristic:
        return str(heuristic)

    from ducta.mlrun.config import MLOpsConfig

    env_path = MLOpsConfig._env("DUCTA_MLOPS_PATH")
    return env_path or DEFAULT_STORAGE_PATH


def _build_storage(storage_path: str) -> LocalStorageBackend:
    return LocalStorageBackend(base_path=storage_path)


def _build_tracker(storage: LocalStorageBackend) -> ExperimentTracker:
    return ExperimentTracker(storage=storage, tracking_path=DEFAULT_TRACKING_PATH)


def _build_registry(storage: LocalStorageBackend) -> ModelRegistry:
    return ModelRegistry(storage=storage, registry_path=DEFAULT_REGISTRY_PATH)


class PolicyUnavailable(Exception):
    """The project exists, but its MLOps settings could not be read."""


def _project_mlops_settings(env: Optional[str]) -> Optional[Dict[str, Any]]:
    """``settings.mlops`` of the project around the current directory.

    ``None`` when there is no project here. Without ``--env`` the base
    project's settings apply. A project that exists but does not load raises
    :class:`PolicyUnavailable`: a gate or a retention rule nobody can read must
    not quietly become "none".
    """
    from pathlib import Path

    from ducta.setting.project.context import find_nearest_project

    if find_nearest_project(Path.cwd()) is None:
        return None
    try:
        from ducta.console.config import ConfigManager
        from ducta.console.execution import ContextInitializer

        config_manager = ConfigManager(base_path=None, require_config=False)
        config_manager.change_to_config_directory()
        context = ContextInitializer(config_manager).initialize(env or "base")
    except Exception as e:  # noqa: BLE001 — reported by the caller
        raise PolicyUnavailable(f"the project does not load: {e}") from e
    mlops = _global_config_of(context).get("mlops") or {}
    return mlops if isinstance(mlops, dict) else {}


def _resolve_promotion_policy(env: Optional[str] = None) -> Optional[PromotionPolicy]:
    """``mlops.promotion_policy``; ``None`` only when there genuinely is none.

    This used to return ``None`` for every failure — and without ``--env`` it
    never looked at all — so a production promotion skipped the gate exactly
    when nobody could see why.
    """
    try:
        return PromotionPolicy.from_settings(_project_mlops_settings(env))
    except ValueError as e:
        raise PolicyUnavailable(str(e)) from e


def experiment_list(
    storage_path: Optional[str],
    env: Optional[str] = None,
    limit: Optional[int] = None,
    pipeline_name: Optional[str] = None,
) -> int:
    """List recent MLOps experiments."""
    resolved_path = _resolve_storage_path(storage_path, env, pipeline_name)
    try:
        tracker = _build_tracker(_build_storage(resolved_path))
        exps = tracker.list_experiments()
        if limit is not None:
            exps = exps[:limit]
        print(f"\nMLOps Experiments (Storage: {resolved_path})")
        print("-" * 60)
        if not exps:
            print("No experiments found.")
            return 0

        for exp in exps:
            print(
                f"ID: {exp.get('experiment_id', 'N/A')} | "
                f"Name: {exp.get('name', 'N/A')} | "
                f"Created: {exp.get('created_at', 'N/A')}"
            )
        print("-" * 60)
        return 0
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error(f"Failed to list experiments: {e}")
        return 1


def _tracker_for(
    storage_path: Optional[str], env: Optional[str], pipeline_name: Optional[str]
) -> "tuple[ExperimentTracker, str]":
    """The tracker a command reads, and the path it was resolved to."""
    resolved_path = _resolve_storage_path(storage_path, env, pipeline_name)
    return _build_tracker(_build_storage(resolved_path)), resolved_path


def _resolve_run_id(tracker: ExperimentTracker, run_id: str) -> str:
    """``run_id`` as typed, or the one run it is a unique prefix of (run ids are UUIDs)."""
    try:
        tracker.get_run(run_id)
        return run_id
    except RunNotFoundError as exc:
        known = [str(r) for r in tracker._load_runs_index()["run_id"]]
        matches = [r for r in known if r.startswith(run_id)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(
                f"'{run_id}' matches {len(matches)} runs; give more characters"
            ) from exc
        raise


def _lookup_failed(error: Exception, resolved_path: str) -> int:
    """One exit-code policy for the read-only experiment commands."""
    if isinstance(error, (RunNotFoundError, ExperimentNotFoundError, ValueError)):
        logger.error(f"{error} (searched {resolved_path}; use --env/--pipeline or --storage-path)")
        return ExitCode.VALIDATION_ERROR.value
    logger.error(f"Experiment command failed: {error}")
    return ExitCode.GENERAL_ERROR.value


def _latest_metrics(run: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in run.metrics:
        latest = run.metric_index.get_latest(key)
        if latest is not None:
            out[key] = latest.value
    return out


def experiment_runs(
    experiment_id: str,
    storage_path: Optional[str],
    env: Optional[str] = None,
    limit: Optional[int] = None,
    pipeline_name: Optional[str] = None,
    status: Optional[str] = None,
    output_format: str = "rich",
) -> int:
    """List the runs of one experiment, newest first."""
    tracker, resolved_path = _tracker_for(storage_path, env, pipeline_name)
    try:
        status_filter = RunStatus(status.upper()) if status else None
        runs: List[Dict[str, Any]] = tracker.list_runs(experiment_id, status_filter=status_filter)
        runs.sort(key=lambda r: str(r.get("created_at", "")), reverse=True)
        if limit is not None:
            runs = runs[:limit]
        if output_format == "json":
            print(json.dumps(runs, indent=2, default=str))
            return 0
        print(f"\nRuns of experiment {experiment_id} (Storage: {resolved_path})")
        print("-" * 60)
        if not runs:
            print("No runs found. `ducta experiment list` shows the experiment ids.")
            return 0
        for run in runs:
            duration = run.get("duration_seconds")
            print(
                f"{run['run_id']} | {run['status']:<9} | {run.get('created_at', 'N/A')} | "
                f"{'-' if duration is None else f'{duration:.1f}s'} | {run.get('name', '')}"
            )
        print("-" * 60)
        return 0
    except Exception as e:  # noqa: BLE001 — mapped to an exit code
        return _lookup_failed(e, resolved_path)


def experiment_show(
    run_id: str,
    storage_path: Optional[str],
    env: Optional[str] = None,
    pipeline_name: Optional[str] = None,
    output_format: str = "rich",
) -> int:
    """Everything one run recorded: parameters, final metrics, tags, artifacts."""
    tracker, resolved_path = _tracker_for(storage_path, env, pipeline_name)
    try:
        run = tracker.get_run(_resolve_run_id(tracker, run_id))
        if output_format == "json":
            print(json.dumps(run.to_dict(), indent=2, default=str))
            return 0
        print(f"\nRun {run.run_id} (Storage: {resolved_path})")
        print("-" * 60)
        print(f"Name:        {run.name}")
        print(f"Experiment:  {run.experiment_id}")
        print(f"Status:      {run.status.value}")
        print(f"Created:     {run.created_at}")
        if run.duration_seconds is not None:
            print(f"Duration:    {run.duration_seconds:.1f}s")
        for title, values in (
            ("Parameters", run.parameters),
            ("Metrics (latest)", _latest_metrics(run)),
            ("Tags", run.tags),
        ):
            print(f"\n{title}:")
            if values:
                width = max(len(str(k)) for k in values)
                for key, value in values.items():
                    print(f"  {str(key):<{width}}  {value}")
            else:
                print("  (none)")
        print(f"\nArtifacts: {len(run.artifacts)}")
        for artifact in run.artifacts:
            print(f"  {artifact}")
        return 0
    except Exception as e:  # noqa: BLE001 — mapped to an exit code
        return _lookup_failed(e, resolved_path)


def experiment_compare(
    run_ids: List[str],
    storage_path: Optional[str],
    env: Optional[str] = None,
    pipeline_name: Optional[str] = None,
    output_format: str = "rich",
    show_internal: bool = False,
) -> int:
    """Parameters and final metrics of several runs side by side.

    The parameters Ducta records itself (``param__code_hash``,
    ``param__environment_snapshot``, the fingerprints …) are left out unless
    *show_internal*: one of them runs to thousands of characters, and the table
    printed rows 11,000 characters wide.
    """
    if len(run_ids) < 2:
        logger.error("compare needs at least two run ids")
        return ExitCode.VALIDATION_ERROR.value
    tracker, resolved_path = _tracker_for(storage_path, env, pipeline_name)
    try:
        frame = tracker.compare_runs([_resolve_run_id(tracker, r) for r in run_ids])
        if not show_internal:
            frame = frame[[c for c in frame.columns if not str(c).startswith("param__")]]
        if output_format == "json":
            print(frame.to_json(orient="records", indent=2))
            return 0
        print(f"\nComparison of {len(frame)} runs (Storage: {resolved_path})")
        print("-" * 60)
        # One row per run is wide; one row per field reads better in a terminal.
        print(frame.set_index("run_id").T.to_string(na_rep="-"))
        return 0
    except Exception as e:  # noqa: BLE001 — mapped to an exit code
        return _lookup_failed(e, resolved_path)


def _parse_model_version(text: Any) -> int:
    """``3`` or ``v3`` as 3. A registry version is the integer it was assigned at
    registration, not a semantic version, so ``1.2.0`` is refused with that explanation
    instead of ``invalid literal for int()``."""
    value = str(text).strip().lower()
    number = value[1:] if value.startswith("v") else value
    if not number.isdigit():
        raise ValueError(
            f"'{text}' is not a model version. Registry versions are whole numbers "
            "(1, 2, 3, ... or v1, v2, ...), assigned when the model is registered."
        )
    return int(number)


def model_list(
    storage_path: Optional[str],
    env: Optional[str] = None,
    pipeline_name: Optional[str] = None,
) -> int:
    """Every registered model and its versions: stage, main metric, when."""
    resolved_path = _resolve_storage_path(storage_path, env, pipeline_name)
    try:
        registry = _build_registry(_build_storage(resolved_path))
        models = registry.list_models()
    except Exception as e:  # noqa: BLE001
        logger.error(f"Failed to list models: {e}")
        return ExitCode.EXECUTION_ERROR.value
    print(f"\nRegistered models (Storage: {resolved_path})")
    print("-" * 72)
    if not models:
        print("No models registered.")
        return ExitCode.SUCCESS.value
    for model in sorted(models, key=lambda m: str(m.get("name"))):
        name = str(model["name"])
        print(f"{name}  ({model.get('framework', '?')})")
        for v in registry.list_model_versions_lite(name):
            stage = str(v.get("stage") or "?")
            marker = "  <- production" if stage == ModelStage.PRODUCTION.value else ""
            print(f"  v{v['version']:<4} {stage:<11} {str(v.get('created_at', ''))[:19]}{marker}")
    print("-" * 72)
    print("ducta model show NAME [--version N]  shows one version's metrics and lineage")
    return ExitCode.SUCCESS.value


def model_show(
    model_name: str,
    version: Optional[str],
    storage_path: Optional[str],
    env: Optional[str] = None,
    pipeline_name: Optional[str] = None,
) -> int:
    """One version (the newest without ``--version``): stage, metrics, schema, lineage."""
    from ducta.mlrun.exceptions import ModelNotFoundError

    resolved_path = _resolve_storage_path(storage_path, env, pipeline_name)
    try:
        number = _parse_model_version(version) if version is not None else None
    except ValueError as e:
        logger.error(str(e))
        return ExitCode.VALIDATION_ERROR.value
    try:
        registry = _build_registry(_build_storage(resolved_path))
        mv = registry.get_model_version(model_name, number)
    except ModelNotFoundError as e:
        logger.error(str(e))
        return ExitCode.VALIDATION_ERROR.value
    except Exception as e:  # noqa: BLE001
        logger.error(f"Failed to read model '{model_name}': {e}")
        return ExitCode.EXECUTION_ERROR.value
    meta = mv.metadata
    rows = [
        ("Model", f"{meta.name} v{mv.version}"),
        ("Stage", getattr(meta.stage, "value", meta.stage)),
        ("Framework", meta.framework),
        ("Registered", mv.created_at),
        ("Updated", mv.updated_at),
        ("Tracked run", mv.experiment_run_id or "-"),
        ("Artifact", mv.artifact_uri),
        ("sha256", mv.artifact_sha256 or "-"),
    ]
    width = max(len(k) for k, _ in rows)
    print()
    for key, value in rows:
        print(f"{key:<{width}}  {value}")
    for title, values in (
        ("Metrics", meta.metrics),
        ("Hyperparameters", meta.hyperparameters),
        ("Input schema", meta.input_schema or {}),
        ("Library versions", meta.framework_versions),
    ):
        if values:
            print(f"\n{title}")
            for key, value in sorted(values.items()):
                print(f"  {key}: {value}")
    return ExitCode.SUCCESS.value


def model_promote(
    model_name: str,
    version: str,
    stage: str,
    storage_path: Optional[str],
    force: bool = False,
    env: Optional[str] = None,
    pipeline_name: Optional[str] = None,
) -> int:
    """Promote a model version to a new stage."""
    resolved_path = _resolve_storage_path(storage_path, env, pipeline_name)
    try:
        target_stage = ModelStage(stage.capitalize())
    except ValueError:
        logger.error(f"Invalid stage '{stage}'. Valid: staging, production, archived")
        return ExitCode.VALIDATION_ERROR.value
    try:
        version_number = _parse_model_version(version)
    except ValueError as e:
        logger.error(str(e))
        return ExitCode.VALIDATION_ERROR.value

    # The gate guards Production only, so only a Production promotion needs it.
    policy: Optional[PromotionPolicy] = None
    if target_stage == ModelStage.PRODUCTION:
        try:
            policy = _resolve_promotion_policy(env)
        except PolicyUnavailable as e:
            if not force:
                logger.error(
                    f"Cannot check the promotion gate: {e}. Fix it, or pass --force to "
                    "promote without the gate (the bypass is audit-logged)."
                )
                return ExitCode.CONFIGURATION_ERROR.value
            logger.warning(f"Promotion gate not checked ({e}); promoting because of --force")

    try:
        registry = _build_registry(_build_storage(resolved_path))
        if policy and target_stage == ModelStage.PRODUCTION:
            logger.info(
                f"Applying promotion policy: {policy.metric} vs {policy.compare_to} "
                f"(min_delta={policy.min_delta:+}, from the {env or 'base'} configuration)"
            )

        registry.promote_model(
            model_name,
            version_number,
            target_stage,
            policy=policy,
            force=force,
        )
        print(
            f"Model '{model_name}' version '{version}' successfully promoted "
            f"to '{target_stage.value}'."
        )
        return 0
    except ModelNotFoundError as e:
        logger.error(f"Failed to promote model: {e}")
        return ExitCode.VALIDATION_ERROR.value
    except PromotionGateError as e:
        logger.error(f"Promotion refused by gate: {e}")
        return ExitCode.EXECUTION_ERROR.value
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error(f"Failed to promote model: {e}")
        return ExitCode.GENERAL_ERROR.value


def _certificate_dir(env: Optional[str]) -> Optional[str]:
    """The environment's run-certificate directory, or None when the project cannot load."""
    context = _discover_context(env)
    if context is None:
        return None
    try:
        from ducta.core.settings import CoreSettings

        return CoreSettings.from_context(context).run_certificate_dir
    except Exception as e:  # noqa: BLE001 — the GC still runs, without the warning
        logger.debug(f"Run certificate directory not resolved: {e}")
        return None


def _pinned_model_versions(env: Optional[str]) -> Dict[tuple, list]:
    """The versions the project's pipelines pin (``model: {version: N}``); none without a project."""
    context = _discover_context(env or "base")
    if context is None:
        return {}
    from ducta.mlrun.gc import pinned_versions

    return pinned_versions(getattr(context, "nodes_config", None))


def model_gc(
    storage_path: Optional[str],
    dry_run: bool = False,
    env: Optional[str] = None,
    pipeline_name: Optional[str] = None,
) -> int:
    """Garbage collect old models."""
    resolved_path = _resolve_storage_path(storage_path, env, pipeline_name)
    # The project's retention rules, as the API applies them. The CLI used to
    # read only environment variables, so a project keeping models for a year
    # lost them after the 90-day default the first time someone ran `model gc`.
    try:
        gc_cfg = (_project_mlops_settings(env) or {}).get("gc")
    except PolicyUnavailable as e:
        if not dry_run:
            logger.error(
                f"Cannot read the project's retention settings ({e}): nothing deleted. "
                "`ducta config validate` says why; --dry-run shows what the defaults would delete."
            )
            return ExitCode.CONFIGURATION_ERROR.value
        logger.warning(f"Retention settings not read ({e}); dry run with the defaults")
        gc_cfg = None
    try:
        from ducta.mlrun.config import MLOpsConfig
        from ducta.mlrun.gc import ModelGarbageCollector

        mlops_config = MLOpsConfig.from_env()
        if isinstance(gc_cfg, dict):
            mlops_config = mlops_config.with_overrides(gc_cfg)
        logger.info(
            f"Keeping the newest {mlops_config.max_versions_per_model} version(s) per model, "
            f"any younger than {mlops_config.model_retention_days} day(s), the one in "
            "Production and any a pipeline pins"
        )
        gc = ModelGarbageCollector(
            storage_path=resolved_path,
            max_versions_per_model=mlops_config.max_versions_per_model,
            model_retention_days=mlops_config.model_retention_days,
            certificate_dir=_certificate_dir(env),
            pinned=_pinned_model_versions(env),
        )
        stats = gc.run(dry_run=dry_run)

        print("\nModel Garbage Collection Stats")
        print("-" * 60)
        print(f"Dry run: {dry_run}")
        print(f"Models processed: {stats.get('models_processed', 0)}")
        print(f"Versions removed: {stats.get('versions_removed', 0)}")
        print(f"Space freed (bytes): {stats.get('bytes_freed', 0)}")
        for v in stats.get("kept_pinned") or []:
            print(
                f"Kept (pinned by a pipeline): {v['name']} v{v['version']} ({', '.join(v['nodes'])})"
            )
        unreproducible = [v for v in stats.get("versions") or [] if v.get("served_in")]
        if unreproducible:
            verb = "would no longer reproduce" if dry_run else "no longer reproduce"
            print(f"Certified runs that {verb} (their model version is gone):")
            for v in unreproducible:
                runs = ", ".join(r[:8] for r in v["served_in"])
                print(f"  {v['name']} v{v['version']}: {runs}")
        print("-" * 60)
        return 0
    except Exception as e:  # noqa: BLE001 — logged: the CLI reports it instead of a traceback
        logger.error(f"Failed to run garbage collection: {e}")
        return 1
