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

import time
import uuid
from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from loguru import logger  # type: ignore

from ducta.check.baseline import BASELINE_META_KEY, baseline_max_age_days, build_baseline
from ducta.check.core import (
    QUALITY_CHECKS_REGISTRY,
    CheckResult,
    CheckSeverity,
    DFAdapter,
    QualityCheckError,
    QualityChecksFailed,
    QualityConfigError,
    QualityGateBlocked,
    QualityReport,
)
from ducta.check.gate import GateBehavior, QualityGateEvaluator, score_and_gate
from ducta.check.measure import measured_once, series_columns
from ducta.check.profiles import QualityProfile, apply_auto_tune, resolve_checks_config
from ducta.check.reporting import QualityReporter  # noqa: F401 — re-exported (ducta-server)
from ducta.check.storage import (
    DEFAULT_PIPELINE_NAME,
    ContextAwareStorageBackend,
    FileStorageBackend,
    StorageBackend,
    quality_root,
    quality_settings,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


#: Default quality storage, under ``${output_path}/${environment}``: visible, so a
#: project can browse or ship its reports (see "Ducta storage convention").


def _config_value(config: Any, key: str, default: Any) -> Any:
    """*key* of a node's quality config, a dict or an object with attributes."""
    if isinstance(config, dict):
        return config.get(key, default)
    return getattr(config, key, default)


def input_dataset_keys(node_config: Dict[str, Any]) -> List[str]:
    """The node's input datasets in the order its DataFrames are loaded."""
    raw = node_config.get("input") or []
    if isinstance(raw, dict):
        return [str(v) for v in raw.values()]
    if isinstance(raw, str):
        return [raw]
    return [str(v) for v in raw]


def _raise_or_warn_gate(
    gate_result: Any,
    dataset_name: str,
    run_id: Optional[str] = None,
    report: Optional[QualityReport] = None,
) -> None:
    """Apply a failed gate's ``behavior``.

    ``warn_only`` logs and lets the node proceed; ``skip_downstream`` and
    ``stop_all`` raise :class:`QualityGateBlocked` (carrying the behavior) so the
    executor can skip descendants or abort. Kept here so both the sanity and
    data-quality gate sites share one policy.
    """
    behavior = getattr(getattr(gate_result, "behavior", None), "value", None) or str(
        getattr(gate_result, "behavior", "skip_downstream")
    )
    if behavior == "warn_only":
        logger.warning(
            "Quality gate '{}' failed for '{}' (score {:.4f}) but behavior=warn_only; continuing. "
            "Triggered: {}",
            getattr(gate_result, "gate_name", "quality_gate"),
            dataset_name,
            getattr(gate_result, "score", 0.0),
            getattr(gate_result, "triggered_rules", []),
        )
        return
    raise QualityGateBlocked(
        gate_result=gate_result, dataset_name=dataset_name, run_id=run_id, report=report
    )


def _replace_result(
    result: "CheckResult",
    *,
    check_name: Optional[str] = None,
    severity: Optional[CheckSeverity] = None,
) -> "CheckResult":
    """Rebuild *result* with one or more fields overridden, carrying over
    everything else — including ``executed_at``, so a rebuilt copy still
    reports when the check actually ran, not when it was rebuilt. Shared by
    ``_rename_result`` and ``_apply_configured_severity``."""
    return result.__class__(
        check_name=check_name if check_name is not None else result.check_name,
        passed=result.passed,
        severity=severity if severity is not None else result.severity,
        message=result.message,
        details=result.details,
        executed_at=result.executed_at,
    )


def _rename_result(result: "CheckResult", check_name: str) -> "CheckResult":
    return _replace_result(result, check_name=check_name)


def _configured_severity(
    check_config_dict: Dict[str, Any], check_name: str
) -> Optional[CheckSeverity]:
    """Resolve a node's ``severity`` override, or ``None`` if it declared none.

    Resolved *before* the check runs so a typo is reported as what it is — a
    configuration error — instead of being swallowed by the execution-error
    handler and surfacing as "check execution failed", which points the reader
    at their data rather than at their config.
    """
    raw = check_config_dict.get("severity")
    if raw is None:
        return None
    try:
        return CheckSeverity.from_str(raw)
    except ValueError as e:
        raise QualityConfigError(f"Invalid severity for check '{check_name}': {e}") from e


def _apply_configured_severity(
    result: "CheckResult", severity: Optional[CheckSeverity]
) -> "CheckResult":
    """Re-stamp a result with the severity the node's check config asked for.

    Each check hard-codes a severity on its class, and ``_create_result``
    resolves it as ``severity or self.severity`` — so a ``severity: "warning"``
    written on a node's check was accepted by the config object and then read by
    nothing. The check stayed an ERROR and still blocked at
    ``quality_gate.max_errors``, which is the opposite of what the key asks for.
    Downgrading is the whole point of it, so it is applied here, at the one
    place holding both the result and the config that produced it.
    """
    if severity is None or severity == result.severity:
        return result
    return _replace_result(result, severity=severity)


def _build_execution_error_result(check_name: str, exc: Exception) -> "CheckResult":
    return CheckResult(
        check_name=check_name,
        passed=False,
        severity=CheckSeverity.ERROR,
        message=f"Check execution failed: {str(exc)}",
        details={"error": str(exc)},
    )


def _build_unknown_check_type_result(check_name: str, registry_key: str) -> "CheckResult":
    # A failed ERROR, not a skip: a typo in `type:` (or an extension that failed to
    # load) must show in `report.passed` and `errors_count`.
    return CheckResult(
        check_name=check_name,
        passed=False,
        severity=CheckSeverity.ERROR,
        message=f"Check type '{registry_key}' not found in registry",
        details={"registry_key": registry_key},
    )


#: Checks that read the stored baseline; the first two also read the history.
def _shift_detected(report: QualityReport) -> bool:
    """Whether a check of *report* found drift or an anomaly (not an inconclusive one)."""
    for result in report.results:
        if result.passed:
            continue
        for verdict in (result.details or {}).values():
            if isinstance(verdict, dict) and (verdict.get("drifted") or verdict.get("anomalous")):
                return True
    return False


_BASELINE_CHECKS = ("anomaly_detection", "incremental_volume", "drift_detection")
_HISTORY_CHECKS = ("anomaly_detection", "incremental_volume")


def execute_check(
    check_name: str,
    check_config_dict: Dict[str, Any],
    df: Any,
    adapter: DFAdapter,
    context_datasets: Optional[Dict[str, Any]] = None,
    *,
    baseline: Any = None,
    history: Optional[List[Any]] = None,
) -> CheckResult:
    """Run one check entry and return its result; it never raises for the data.

    The one place both phases resolve an entry: ``type:`` (a named instance) or the
    entry name picks the class, ``severity:`` re-stamps the result, and the result
    carries the entry name. An unknown type and a check that cannot even be built
    come back as failed ERROR results; the caller decides what fail_fast does with
    them. A misspelled ``severity`` raises ``QualityConfigError``: it is the config
    that is wrong, not the data.
    """
    registry_key = check_config_dict.get("type") or check_name
    check_class = QUALITY_CHECKS_REGISTRY.get(registry_key)
    if not check_class:
        logger.warning(f"Unknown check type: '{registry_key}' (entry: '{check_name}')")
        return _build_unknown_check_type_result(check_name, registry_key)

    configured_severity = _configured_severity(check_config_dict, check_name)
    try:
        check = check_class()
        # Named-instance entries carry ``type`` as an attribute; no built-in check
        # reads a ``type`` attribute, so it confuses nothing.
        check_config = SimpleNamespace(**check_config_dict)
        # Looked up by type, so a named instance of a temporal check gets them too.
        if registry_key in _BASELINE_CHECKS:
            check_config._baseline = baseline
        if registry_key in _HISTORY_CHECKS:
            check_config._history = history if history is not None else []
            # The name this entry reports under: the history says which checks failed
            # by that name.
            check_config._entry_name = check_name
        logger.debug(f"Executing check '{registry_key}' (as '{check_name}')")
        result = check.run(df, check_config, adapter, context_datasets)
    except Exception as e:  # noqa: BLE001 — logged: one check's failure is a result, not a crash of the gate
        logger.error(f"Error executing check '{check_name}': {e}")
        return _build_execution_error_result(check_name, e)

    # Applied before the caller consults fail_fast, so a check the config
    # downgraded to a warning does not abort the run.
    result = _apply_configured_severity(result, configured_severity)
    if registry_key != check_name:
        result = _rename_result(result, check_name)
    return result


def _check_error(result: CheckResult, node_name: str) -> QualityCheckError:
    """The error a failed ERROR check of the sanity phase raises."""
    return QualityCheckError(
        check_name=result.check_name,
        message=result.message,
        node_name=node_name,
        severity=result.severity.value,
    )


def _enabled_entries(checks_config: Dict[str, Any]) -> List[Any]:
    """The ``(name, config)`` entries that run: dicts without ``enabled: false``."""
    entries = []
    for check_name, check_config_dict in checks_config.items():
        if not isinstance(check_config_dict, dict):
            continue
        if not check_config_dict.get("enabled", True):
            logger.debug(f"Check '{check_name}' disabled")
            continue
        entries.append((check_name, check_config_dict))
    return entries


class SanityPhaseRunner:
    """Orchestrates sanity checks on node inputs (pre-execution phase).

    Sanity checks are structural validations running on inputs before expensive
    processing occurs. Typically run at the NodeExecutor level.
    """

    def __init__(
        self,
        fail_fast: bool = True,
        profiles: Optional[Dict[str, QualityProfile]] = None,
        global_gate_config: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Initialize sanity phase runner."""
        self.fail_fast = fail_fast
        self._profiles: Dict[str, QualityProfile] = profiles or {}
        self._global_gate_config: Optional[Dict[str, Any]] = global_gate_config

    def run_node_checks(
        self,
        dfs: List[Any],
        node_config: dict,
        node_name: str,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> QualityReport:
        """Run sanity checks on one of a node's inputs (``input_index``, default the first).

        *pipeline_name* is accepted for symmetry with the validation phase; the
        sanity report is persisted by the caller.
        """
        start_time = time.time()
        sanity: Any = node_config.get("sanity_checks")
        df = self._checked_input(sanity, dfs, node_name)
        if df is None:
            return QualityReport(dataset_name=node_name, passed=True, results=[])
        try:
            adapter = DFAdapter(df)
        except Exception as e:  # noqa: BLE001 — logged: the node fails, the run does not crash here
            logger.error(f"Failed to create DFAdapter for node '{node_name}': {e}")
            return QualityReport(
                dataset_name=node_name,
                passed=False,
                results=[],
                elapsed_seconds=time.time() - start_time,
            )

        # The node's own fail_fast wins over the runner's (preflight shares one
        # runner across nodes). A declared gate decides what a failure means, so
        # with one the checks all run and the gate rules, as in the data-quality phase.
        configured_fail_fast = sanity.get("fail_fast", self.fail_fast)
        gate_declared = bool(sanity.get("sanity_gate") or self._global_gate_config)
        checks_config = resolve_checks_config(
            sanity.get("checks", {}), sanity.get("profile"), self._profiles
        )
        results = self._run_entries(
            df, adapter, checks_config, configured_fail_fast and not gate_declared, node_name
        )
        report = QualityReport(
            dataset_name=node_name,
            passed=all(r.passed for r in results),
            results=results,
            elapsed_seconds=time.time() - start_time,
        )
        self._decide(report, sanity.get("sanity_gate"), configured_fail_fast, node_name)
        return report

    @staticmethod
    def _checked_input(sanity: Any, dfs: List[Any], node_name: str) -> Any:
        """The input the sanity checks run on, or None when there is nothing to check."""
        if not sanity:
            return None
        if not isinstance(sanity, dict):
            logger.warning(f"Invalid sanity_checks config for node '{node_name}'")
            return None
        if not sanity.get("enabled", True):
            return None
        if not dfs:
            logger.warning(f"Node '{node_name}' has no input DataFrames")
            return None
        index = sanity.get("input_index", 0)
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(dfs):
            # Never fall back to input 0: the input meant would go unchecked.
            raise QualityConfigError(
                f"Node '{node_name}': sanity_checks.input_index={index!r} does not "
                f"name one of its {len(dfs)} input(s) (0 to {len(dfs) - 1})"
            )
        return dfs[index]

    @staticmethod
    def _run_entries(
        df: Any, adapter: DFAdapter, checks_config: Dict[str, Any], fail_fast: bool, node_name: str
    ) -> List[CheckResult]:
        """Each enabled check's result; with *fail_fast* the first ERROR raises."""
        results: List[CheckResult] = []
        entries = _enabled_entries(checks_config)
        with measured_once(df, adapter, entries):
            for check_name, check_config_dict in entries:
                result = execute_check(check_name, check_config_dict, df, adapter, None)
                results.append(result)
                if fail_fast and result.is_error:
                    raise _check_error(result, node_name)
        return results

    def _decide(
        self, report: QualityReport, node_gate_cfg: Any, fail_fast: bool, node_name: str
    ) -> None:
        """Score the report and let its gate decide; with no gate, an ERROR fails the node."""
        try:
            gate_result = score_and_gate(report, node_gate_cfg, self._global_gate_config)
        except Exception as e:
            # A declared gate that cannot be evaluated (`max_errors: null`) fails the
            # node closed, as in the data-quality phase.
            logger.exception(f"Sanity gate evaluation failed for node '{node_name}': {e}")
            raise
        if gate_result is not None and not gate_result.passed:
            _raise_or_warn_gate(gate_result, node_name, report=report)
        # A gate that evaluated has had its say (`warn_only`: carry on). A disabled
        # gate decides nothing: the node is judged as if none were declared.
        if report.gate_decided:
            return
        errors = [r for r in report.results if r.is_error]
        if errors and fail_fast:
            raise _check_error(errors[0], node_name)
        if errors:
            raise QualityChecksFailed(report.results, node_name, report=report)

    def _preflight_node(
        self,
        dfs: List[Any],
        node_config: dict,
        node_name: str,
        pipeline_name: str,
    ) -> QualityReport:
        """One node's preflight report.

        ``sanity_checks.inputs: {dataset: {checks, gate, ...}}`` (what a catalog
        entry's ``quality`` block compiles to) is a contract per input dataset:
        each is checked against the DataFrame of that dataset, as the real run
        does (``QualityCheckExecutor._run_input_contracts``), and the verdicts are
        merged into one report. Without this the preflight saw a node with no
        checks, and ``--sanity-only`` passed what the run then rejected.
        """
        sanity_config = node_config.get("sanity_checks") or {}
        contracts = sanity_config.get("inputs")
        if not isinstance(contracts, dict) or not contracts:
            return self.run_node_checks(dfs, node_config, node_name, pipeline_name=pipeline_name)

        keys = input_dataset_keys(node_config)
        merged = QualityReport(dataset_name=node_name, passed=True, results=[])
        # Each dataset's own verdict: the run reuses it instead of checking the
        # same source again when the node starts (see contract_reports below).
        contract_reports: Dict[str, QualityReport] = {}
        for dataset, block in contracts.items():
            if not isinstance(block, dict) or block.get("enabled", True) is False:
                continue
            if dataset not in keys:
                logger.warning(
                    "Node '{}': contract for '{}' ignored — the node does not read it",
                    node_name,
                    dataset,
                )
                continue
            single = {k: v for k, v in block.items() if k != "gate"}
            if "gate" in block:
                single["sanity_gate"] = block["gate"]
            single["input_index"] = keys.index(dataset)
            report = self.run_node_checks(
                dfs,
                {**node_config, "sanity_checks": single},
                node_name,
                pipeline_name=pipeline_name,
            )
            contract_reports[dataset] = report
            merged.results.extend(report.results)
            merged.passed = merged.passed and report.passed
            merged.elapsed_seconds += report.elapsed_seconds
            merged.score = min(merged.score, report.score)
            merged.gate_decided = merged.gate_decided or report.gate_decided
        if contract_reports:
            merged.contract_reports = contract_reports  # type: ignore[attr-defined]
            merged.dataset_name = ", ".join(contract_reports)
        return merged

    def _preflight_outcome(
        self, dfs: List[Any], node_config: dict, node_name: str, pipeline_name: str
    ) -> Optional[QualityReport]:
        """One node's preflight verdict: its report, or a failed one when it raised."""
        try:
            return self._preflight_node(dfs, node_config, node_name, pipeline_name)
        except QualityGateBlocked as e:
            behavior = getattr(e.gate_result, "behavior", GateBehavior.STOP_ALL)
            if behavior == GateBehavior.STOP_ALL:
                raise
            logger.warning(
                f"Preflight gate blocked node '{node_name}' (behavior={behavior}); "
                "continuing preflight — real per-node execution will enforce this gate."
            )
            return QualityReport(
                dataset_name=node_name,
                passed=False,
                results=[],
                score=getattr(e.gate_result, "score", 0.0),
            )
        except QualityChecksFailed as e:
            return QualityReport(dataset_name=node_name, passed=False, results=e.results)
        except QualityCheckError as e:
            # The node's own fail_fast raised; only a fail-fast runner stops the scan.
            if self.fail_fast:
                raise
            logger.warning(
                f"Node '{node_name}' aborted its own checks early "
                f"(sanity_checks.fail_fast): {e}. Continuing preflight for remaining nodes."
            )
            return QualityReport(dataset_name=node_name, passed=False, results=[])
        except Exception as e:
            logger.error(f"Preflight check failed for node '{node_name}': {e}")
            if self.fail_fast:
                raise
            return None

    def run_preflight_checks(
        self,
        pipeline_config: dict,
        context: Any,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, QualityReport]:
        """Run every node's sanity checks before the pipeline runs.

        Inputs load as in a real run (``InputLoader``, in the run's date window);
        a node whose input an earlier node produces is skipped. A node that fails
        becomes a ``passed=False`` report and the scan goes on, unless the runner
        fails fast or its gate says ``stop_all``. ``skip_downstream`` has no
        downstream in this flat scan: the real run enforces it per node.
        """
        from ducta.gate.exceptions import MissingDependencyError
        from ducta.gate.input import InputLoader

        reports: Dict[str, QualityReport] = {}

        nodes_config = pipeline_config.get("nodes", {})
        if not nodes_config:
            logger.info("No nodes in pipeline config")
            return reports

        loader = InputLoader(context)

        for node_name, node_config in nodes_config.items():
            sanity_config = node_config.get("sanity_checks")
            if not sanity_config or not sanity_config.get("enabled", True):
                logger.debug(f"Skipping preflight checks for node '{node_name}'")
                continue

            try:
                # The run's window: an incremental input is checked on what the
                # run will read, not on the whole table.
                dfs = loader.load_inputs(node_config, node_name, start_date, end_date)
            except MissingDependencyError as e:
                logger.info(
                    f"Skipping preflight for node '{node_name}': input not yet available ({e})"
                )
                continue
            except Exception as e:
                logger.error(f"Failed to load inputs for node '{node_name}': {e}")
                if self.fail_fast:
                    raise
                continue

            if not dfs:
                continue

            report = self._preflight_outcome(dfs, node_config, node_name, pipeline_name)
            if report is not None:
                reports[node_name] = report

        return reports


class ValidationPhaseRunner:
    """Orchestrates data quality checks on dataset outputs."""

    def __init__(
        self,
        workspace_path: str = ".",
        storage_backend: Optional[StorageBackend] = None,
        fail_fast: bool = False,
        profiles: Optional[Dict[str, QualityProfile]] = None,
        context: Optional[Any] = None,
        global_gate_config: Optional[Dict[str, Any]] = None,
        format: Optional[str] = None,
    ) -> None:
        """Initialize validation phase runner."""
        if context is not None:
            output_cfg = quality_settings(context)
            output_fmt = format or output_cfg.get("format", "json")
            writer_options = output_cfg.get("writer_options", {})
            base_path = quality_root(context)
            if not format and not output_cfg.get("format"):
                from ducta.gate.constants import is_cloud_path

                if is_cloud_path(str(base_path)):
                    # JSON reports are local files; a cloud location with no format
                    # chosen gets parquet instead of failing every quality node.
                    output_fmt = "parquet"

            self.workspace_path = base_path
            self.storage = storage_backend or ContextAwareStorageBackend(
                context, format=output_fmt, base_path=base_path, writer_options=writer_options
            )
        else:
            self.workspace_path = workspace_path
            self.storage = storage_backend or FileStorageBackend(workspace_path)
        self.fail_fast = fail_fast
        self._profiles: Dict[str, QualityProfile] = profiles or {}
        self._global_gate_config: Optional[Dict[str, Any]] = global_gate_config
        self.baseline_max_age_days = baseline_max_age_days(context)

        logger.debug(f"ValidationPhaseRunner initialized at {self.workspace_path}")

    def _baseline_is_stale(self, baseline: Dict[str, Any]) -> bool:
        """Whether *baseline* is older than ``baseline_max_age_days`` (0: never).

        A baseline without a date predates the dated ones: it is renewed too, by the
        next run that passes, which also gives its number columns the decile cuts
        ``drift_detection`` needs.
        """
        if not self.baseline_max_age_days:
            return False
        from datetime import datetime, timedelta, timezone

        meta = baseline.get(BASELINE_META_KEY)
        created = meta.get("created_at") if isinstance(meta, dict) else None
        try:
            taken = datetime.fromisoformat(str(created))
        except ValueError:
            return True
        if taken.tzinfo is None:
            taken = taken.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - taken > timedelta(days=self.baseline_max_age_days)

    def run(
        self,
        dataset_name: str,
        df: Any,
        config: Dict[str, Any],
        context_datasets: Optional[Dict[str, Any]] = None,
        run_id: Optional[str] = None,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> QualityReport:
        """Execute validation checks on a dataset.

        *pipeline_name* scopes every report/baseline/history read+write on
        this run under its own bucket (see ``ducta.check.storage
        .StorageBackend``), so two pipelines with a node of the same name
        never mix or overwrite each other's quality history.

        The steps, in this order: run the checks, score them, save the report
        (and the first run's baseline), evaluate the gate and save its result,
        append to the history, then raise if the gate blocks or a check failed.
        """
        run_id = run_id or str(uuid.uuid4())[:8]
        start_time = time.perf_counter()

        logger.debug(
            f"Starting validation run {run_id} for dataset '{dataset_name}' "
            f"(pipeline '{pipeline_name}')"
        )

        held = ExitStack()
        try:
            adapter = DFAdapter(df)
            logger.debug(f"Detected DataFrame engine: {adapter.engine}")

            if not _config_value(config, "enabled", True):
                logger.info(f"Validation checks disabled for '{dataset_name}'")
                return QualityReport(
                    dataset_name=dataset_name,
                    passed=True,
                    run_id=run_id,
                    workspace_path=self.workspace_path,
                )

            # Baseline and history feed the temporal checks.
            read_warnings: List[str] = []
            baseline, baseline_readable = self._read_state(
                "baseline", self.storage.load_baseline, dataset_name, pipeline_name, read_warnings
            )
            history, _ = self._read_state(
                "history", self.storage.load_history, dataset_name, pipeline_name, read_warnings
            )
            history = history or []

            raw_checks = _config_value(config, "checks", {})
            profile_name = _config_value(config, "profile", None)
            checks_config = resolve_checks_config(
                raw_checks if isinstance(raw_checks, dict) else {}, profile_name, self._profiles
            )
            node_gate_cfg = self._node_gate_config(
                config, profile_name, dataset_name, pipeline_name
            )
            # As in the sanity phase: a declared gate decides what the failures mean,
            # so fail_fast must not abort before it is evaluated (a `warn_only` gate
            # would be overruled by the first ERROR). A gate that turns out to be
            # disabled decides nothing, and the errors raise below as without one.
            fail_fast = self.fail_fast and not (node_gate_cfg or self._global_gate_config)
            # Held until the baseline and the history are written: they measure too.
            held.enter_context(measured_once(df, adapter, _enabled_entries(checks_config)))
            results = self._run_checks(
                df,
                adapter,
                checks_config,
                baseline,
                history,
                context_datasets,
                dataset_name=dataset_name,
                run_id=run_id,
                pipeline_name=pipeline_name,
                start_time=start_time,
                fail_fast=fail_fast,
            )

            report = QualityReport(
                dataset_name=dataset_name,
                passed=all(r.passed for r in results),
                results=results,
                run_id=run_id,
                workspace_path=self.workspace_path,
                elapsed_seconds=time.perf_counter() - start_time,
            )
            report.persistence_warnings.extend(read_warnings)
            try:
                dq_gate_result = score_and_gate(report, node_gate_cfg, self._global_gate_config)
            except Exception as e:
                logger.exception(f"Quality gate evaluation failed: {e}")
                raise
            finally:
                self._persist_report(report, run_id, dataset_name, pipeline_name)
            if dq_gate_result is not None:
                self._save_gate_result(dq_gate_result, report, run_id, dataset_name, pipeline_name)
            if baseline_readable and (not baseline or self._baseline_is_stale(baseline)):
                self._save_first_baseline(
                    report,
                    dq_gate_result,
                    df,
                    adapter,
                    dataset_name,
                    pipeline_name,
                    renewing=bool(baseline),
                )

            # Appended AFTER the gate so its action is recorded.
            try:
                self._append_to_history(
                    dataset_name,
                    adapter,
                    report=report,
                    gate_action=dq_gate_result.action.value if dq_gate_result else None,
                    pipeline_name=pipeline_name,
                    metric_columns=series_columns(_enabled_entries(checks_config)),
                )
                logger.debug(f"Updated history for '{dataset_name}'")
            except Exception as e:  # noqa: BLE001 — logged: one check's failure is a result, not a crash of the gate
                logger.warning(f"Failed to update history: {e}")
                report.persistence_warnings.append(f"Failed to update history: {e}")

            # Raise if gate decision is BLOCK (after history is safely written)
            if dq_gate_result is not None and not dq_gate_result.passed:
                _raise_or_warn_gate(dq_gate_result, dataset_name, run_id=run_id, report=report)

            # No gate decided: the errors fail the node (AFTER the gate so its result
            # is persisted). Not when a gate decided: as at the sanity site, its
            # `warn_only` means "log and carry on", and raising here regardless
            # would take the node down for failures the gate declared tolerable.
            if dq_gate_result is None:
                errors = [r for r in results if r.is_error]
                if errors:
                    raise QualityChecksFailed(results, dataset_name, run_id, report=report)

            logger.debug(
                f"Validation run {run_id} completed for '{dataset_name}' - {report.passed}"
            )
            return report

        except (QualityChecksFailed, QualityGateBlocked):
            raise
        except Exception as e:
            logger.exception(f"Validation runner failed: {e}")
            raise
        finally:
            held.close()

    def _run_checks(
        self,
        df: Any,
        adapter: DFAdapter,
        checks_config: Dict[str, Any],
        baseline: Any,
        history: List[Any],
        context_datasets: Optional[Dict[str, Any]],
        *,
        dataset_name: str,
        run_id: str,
        pipeline_name: str,
        start_time: float,
        fail_fast: Optional[bool] = None,
    ) -> List["CheckResult"]:
        """Run every enabled check; under ``fail_fast`` the first error aborts the run."""
        fail_fast = self.fail_fast if fail_fast is None else fail_fast
        results: List["CheckResult"] = []
        for check_name, check_config_dict in _enabled_entries(checks_config):
            result = execute_check(
                check_name,
                check_config_dict,
                df,
                adapter,
                context_datasets,
                baseline=baseline,
                history=history,
            )
            results.append(result)
            if fail_fast and result.is_error:
                self._abort_with_failure(
                    dataset_name, results, result, run_id, pipeline_name, start_time
                )
        return results

    def _node_gate_config(
        self, config: Any, profile_name: Optional[str], dataset_name: str, pipeline_name: str
    ) -> Any:
        """The node's ``quality_gate`` as a dict, auto-tuned by its profile."""
        node_gate_cfg = _config_value(config, "quality_gate", None)
        if node_gate_cfg is not None and hasattr(node_gate_cfg, "model_dump"):
            node_gate_cfg = node_gate_cfg.model_dump(exclude_none=True)
        return apply_auto_tune(
            self._profiles.get(profile_name) if profile_name else None,
            node_gate_cfg,
            dataset_name,
            self.storage,
            pipeline_name,
            global_gate_cfg=self._global_gate_config,
        )

    def _read_state(
        self,
        what: str,
        load: Callable[[str, str], Any],
        dataset_name: str,
        pipeline_name: str,
        warnings: List[str],
    ) -> Any:
        """``(value, readable)``: the stored baseline/history, or ``(None, False)``.

        A read that fails is not "there is none": treating it as absent rebuilt the
        baseline from today's data after one transient error, so the comparison
        point moved without anyone asking. It is reported, and nothing is saved over
        it on this run.
        """
        try:
            return load(dataset_name, pipeline_name), True
        except Exception as e:  # noqa: BLE001 — reported on the report, the checks still run
            logger.warning(f"Could not read the {what} of '{dataset_name}': {e}")
            warnings.append(f"Could not read the {what}: {e}")
            return None, False

    def _persist_report(
        self, report: QualityReport, run_id: str, dataset_name: str, pipeline_name: str
    ) -> None:
        """Save the report. A failure is a warning on the report."""
        try:
            self.storage.save_report(report.to_dict(), run_id, dataset_name, pipeline_name)
            logger.debug(f"Saved validation report {run_id}")
        except Exception as e:  # noqa: BLE001 — logged: one check's failure is a result, not a crash of the gate
            logger.warning(f"Failed to save validation report: {e}")
            report.persistence_warnings.append(f"Failed to save validation report: {e}")

    def _save_first_baseline(
        self,
        report: QualityReport,
        gate_result: Any,
        df: Any,
        adapter: DFAdapter,
        dataset_name: str,
        pipeline_name: str,
        *,
        renewing: bool = False,
    ) -> None:
        """Save (or renew) the baseline from this run, if it is one to compare with.

        Called when there is none yet, or when the one there is older than
        ``baseline_max_age_days``. It must come from data that passed: a load the
        gate blocked, as the reference, would make every good load after it read as
        an anomaly, for good. A run with ERROR failures, or one its gate did
        not pass (``warn_only`` included), leaves it for the next run.
        """
        if report.errors_count or (gate_result is not None and not gate_result.passed):
            logger.warning(
                f"No baseline saved for '{dataset_name}': this run did not pass; "
                "the next run that passes will save it"
            )
            return
        if renewing and _shift_detected(report):
            # Drift or an anomaly reported at WARNING still passes the gate; renewing
            # from this data would make the shift the reference and hide it.
            logger.warning(
                f"Baseline of '{dataset_name}' not renewed: this run's data drifted "
                "from it; the next run without drift renews it"
            )
            return
        try:
            self._create_and_save_baseline(df, adapter, dataset_name, pipeline_name)
            logger.debug(f"Created baseline for '{dataset_name}'")
        except Exception as e:  # noqa: BLE001 — logged: one check's failure is a result, not a crash of the gate
            logger.warning(f"Failed to create baseline: {e}")
            report.persistence_warnings.append(f"Failed to create baseline: {e}")

    def _save_gate_result(
        self,
        gate_result: Any,
        report: QualityReport,
        run_id: str,
        dataset_name: str,
        pipeline_name: str,
    ) -> None:
        """Keep the gate's decision next to the report; a failed save is a report warning."""
        try:
            self.storage.save_gate_result(
                gate_result.to_dict(), run_id, dataset_name, pipeline_name
            )
        except Exception as e:  # noqa: BLE001 — reported on the report, the gate still decides
            logger.warning(f"Failed to save gate result: {e}")
            report.persistence_warnings.append(f"Failed to save gate result: {e}")

    def _abort_with_failure(
        self,
        dataset_name: str,
        results: list,
        failing_result: "CheckResult",
        run_id: str,
        pipeline_name: str,
        start_time: float,
    ) -> None:
        """Build+save the report so far and raise ``QualityChecksFailed`` for
        *failing_result*. Shared by the three fail-fast abort points in
        ``run()`` (unknown check type, a failed ERROR-severity check, and an
        exception during check execution) — always raises, never returns."""
        elapsed = time.perf_counter() - start_time
        report = QualityReport(
            dataset_name=dataset_name,
            passed=False,
            results=results,
            run_id=run_id,
            workspace_path=self.workspace_path,
            elapsed_seconds=elapsed,
        )
        # Unweighted: the node's gate (and its weights) is not resolved yet here.
        report.score = QualityGateEvaluator.compute_score(report, {})
        # A failed save is logged, not raised: it would replace the check failure
        # (the reason the node stops) with a storage error.
        self._persist_report(report, run_id, dataset_name, pipeline_name)
        raise QualityChecksFailed([failing_result], dataset_name, run_id)

    def _create_and_save_baseline(
        self,
        df: Any,
        adapter: DFAdapter,
        dataset_name: str,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> None:
        """Save today's data as the reference the baseline checks compare with."""
        self.storage.save_baseline(build_baseline(adapter), dataset_name, pipeline_name)

    def _append_to_history(
        self,
        dataset_name: str,
        adapter: DFAdapter,
        report: Optional[QualityReport] = None,
        gate_action: Optional[str] = None,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
        metric_columns: Optional[List[str]] = None,
    ) -> None:
        """Append run metrics to history. Errors propagate: the caller records them in
        ``report.persistence_warnings``.

        ``metrics`` keeps, per column in *metric_columns* (those ``anomaly_detection``
        watches), its mean and null rate on this run: the series the next runs are
        compared with. They come from the measurements the checks already took.
        """
        from datetime import datetime, timezone

        metric_entry: Dict[str, Any] = {
            "row_count": adapter.count(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "score": report.score if report is not None else 1.0,
            "errors_count": report.errors_count if report is not None else 0,
            "warnings_count": report.warnings_count if report is not None else 0,
            "gate_action": gate_action or "none",
        }
        if metric_columns:
            metric_entry["metrics"] = adapter.column_metrics(metric_columns)
        if report is not None:
            # ERROR failures only: a warning (a stale baseline, a drift kept at
            # WARNING) does not make the run's metrics untrustworthy, and counting it
            # kept anomaly_detection's series empty for as long as it lasted.
            metric_entry["failed_checks"] = sorted(
                {r.check_name for r in report.results if r.is_error}
            )
        self.storage.append_history(dataset_name, metric_entry, pipeline_name)
