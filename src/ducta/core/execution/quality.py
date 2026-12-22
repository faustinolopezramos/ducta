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

Sanity and data-quality phases around a node's execution.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, cast

from loguru import logger  # type: ignore

from ducta.check import (
    QualityOutputConfig,
    QualityReport,
    QualityReporter,
    SanityPhaseRunner,
)
from ducta.check.engine import input_dataset_keys
from ducta.core.errors import SanityCheckFailedError
from ducta.core.ledger import ledger_for
from ducta.core.settings import CoreSettings


class PreflightVerdict:
    """A contract the preflight already checked and passed, in this run.

    The node reading the dataset reuses it: the source used to be checked twice,
    printing the same table twice. Recorded for the certificate when the node
    reaches it, as a contract checked by the node is.
    """

    def __init__(self, report: QualityReport) -> None:
        self.report = report


def contract_cache(context: Any) -> Dict[str, Any]:
    """The run's dataset-contract verdicts (``{dataset: report | error | PreflightVerdict}``)."""
    run_id = getattr(ledger_for(context), "run_id", None) or "no-run"
    store = getattr(context, "_ducta_contract_results", None)
    if not isinstance(store, dict) or store.get("run_id") != run_id:
        store = {"run_id": run_id, "results": {}}
        try:
            context._ducta_contract_results = store
        except (AttributeError, TypeError):
            pass
    return cast(Dict[str, Any], store["results"])


def seed_preflight_verdicts(context: Any, reports: Dict[str, Any]) -> None:
    """Keep the contracts the preflight passed, so the nodes do not check them again.

    Only passed verdicts: a failed one is left for the node, which enforces it.
    """
    try:
        cache = contract_cache(context)
        for report in reports.values():
            for dataset, single in (getattr(report, "contract_reports", None) or {}).items():
                if getattr(single, "passed", False) and dataset not in cache:
                    cache[dataset] = PreflightVerdict(single)
    except Exception as e:  # noqa: BLE001 — an optimisation: the nodes check again without it
        logger.debug("Could not keep the preflight verdicts: {}", e)


def render_blocked_report(error: BaseException) -> None:
    """Print the report a blocking verdict carries, as a passing run prints its own.

    A gate that blocked (or checks that failed with no gate) used to show only a
    count ("1 ERROR failure(s) exceed max_errors 0"): which check failed, and
    why, was only in the stored report. Display only: never changes the outcome.
    """
    report = getattr(error, "report", None)
    if report is None or getattr(error, "_ducta_report_shown", False):
        return
    try:
        QualityReporter().render_report(report)
        setattr(error, "_ducta_report_shown", True)
    except Exception as e:  # noqa: BLE001 — display only
        logger.debug("Could not render the blocking quality report: {}", e)


class QualityCheckExecutor:
    """Runs pre- and post-execution quality checks for a node."""

    DEFAULT_ML_SANITY_CONFIG: Dict[str, Any] = {
        "enabled": True,
        "fail_fast": True,
        "checks": {"empty_dataset": {}},
    }

    def __init__(
        self,
        context: Any,
        quality_output_manager: Optional[Any] = None,
        settings: Optional[CoreSettings] = None,
    ) -> None:
        self.context = context
        self.settings = settings or CoreSettings.from_context(context)
        self._ledger = ledger_for(context)
        self.quality_output_manager = quality_output_manager

    def _load_quality_profiles(self) -> Dict[str, Any]:
        """Load quality profiles from global_config."""
        try:
            from ducta.check.profiles import load_profiles as _load_profiles

            gs = getattr(self.context, "global_config", {}) or {}
            return _load_profiles(gs) if isinstance(gs, dict) else {}
        except Exception:  # noqa: BLE001 — falls back: quality profiles are optional
            return {}

    def _ml_default_sanity_enabled(self) -> bool:
        """Whether global config allow the default ML sanity checks (on by default)."""
        return self.settings.ml_default_sanity_checks

    def _deposit_quality_summary(
        self, node_name: str, phase: str, report: Any, dataset: Optional[str] = None
    ) -> None:
        """Record a compact quality summary on the context so it reaches the certificate.

        Deposited for every node whose checks ran and did not abort (pass or
        warn_only) — no ``output.enabled`` required. Best-effort; never raises.
        """
        if report is None:
            return
        try:
            entry = {
                "node": node_name,
                "phase": phase,
                "passed": bool(getattr(report, "passed", True)),
                "score": round(float(getattr(report, "score", 1.0)), 4),
                "errors": int(getattr(report, "errors_count", 0)),
                "warnings": int(getattr(report, "warnings_count", 0)),
                "checks": int(getattr(report, "checks_count", 0)),
            }
            # Which checks did not pass, whatever their severity: a warning-level
            # prediction_drift is what a pipeline's `retrain:` reacts to.
            failed = sorted(
                {
                    str(r.check_name)
                    for r in getattr(report, "results", None) or []
                    if getattr(r, "passed", True) is False and getattr(r, "check_name", None)
                }
            )
            if failed:
                entry["failed_checks"] = failed
            if dataset is not None:
                entry["dataset"] = dataset
            self._ledger.record_quality(entry)
        except Exception as e:  # noqa: BLE001
            logger.debug("Could not deposit quality summary for '{}': {}", node_name, e)

    def _deposit_quality_abort(self, node_name: str, phase: str, error: Exception) -> None:
        """Record the quality outcome that *aborted* the run."""
        try:
            entry: Dict[str, Any] = {
                "node": node_name,
                "phase": phase,
                "passed": False,
                "score": 0.0,
                "errors": int(getattr(error, "errors_count", 1) or 1),
                "warnings": int(getattr(error, "warnings_count", 0) or 0),
                "checks": len(getattr(error, "results", []) or []),
                "aborted": True,
                "reason": str(error),
            }
            # A gate that blocks on drift is when a pipeline's `retrain:` matters most.
            failed = sorted(
                {
                    str(r.check_name)
                    for r in getattr(error, "results", None) or []
                    if getattr(r, "passed", True) is False and getattr(r, "check_name", None)
                }
            )
            gate_result = getattr(error, "gate_result", None)
            failed = sorted(set(failed) | set(getattr(gate_result, "failed_checks", None) or []))
            if failed:
                entry["failed_checks"] = failed
            if gate_result is not None:
                entry["gate"] = getattr(gate_result, "gate_name", None)
                entry["triggered_rules"] = list(getattr(gate_result, "triggered_rules", []) or [])
            self._ledger.record_quality(entry)
        except Exception as e:  # noqa: BLE001
            logger.debug("Could not deposit quality abort for '{}': {}", node_name, e)

    def run_sanity_checks(
        self,
        dfs: List[Any],
        node_config: Dict[str, Any],
        node_name: str,
        pipeline_type: Optional[str] = None,
        pipeline_name: Optional[str] = None,
    ) -> Optional[QualityReport]:
        """Run sanity checks on node input DataFrames if configured.

        ``sanity_checks.inputs: {dataset: {checks, gate, ...}}`` validates each
        named input (dataset contracts, see :meth:`_run_input_contracts`) and
        returns one report per contract; the single-input form
        (``checks`` + ``input_index``) returns one report.
        """
        sanity_config = node_config.get("sanity_checks")
        if isinstance(sanity_config, dict) and sanity_config.get("inputs"):
            return self._run_input_contracts(  # type: ignore[return-value]
                dfs, node_config, node_name, sanity_config["inputs"], pipeline_name
            )
        return self._run_single_sanity(dfs, node_config, node_name, pipeline_type, pipeline_name)

    def _run_input_contracts(
        self,
        dfs: List[Any],
        node_config: Dict[str, Any],
        node_name: str,
        contracts: Dict[str, Any],
        pipeline_name: Optional[str],
    ) -> Optional[List[QualityReport]]:
        """Validate each input dataset against its contract.

        A contract belongs to a dataset, not a node: when three nodes read the
        same dataset in one run it is checked once, and every consumer gets the
        same verdict — a failed contract blocks each of them, not only the first.
        """
        keys = input_dataset_keys(node_config)
        cache = self._contract_cache()
        reports: List[QualityReport] = []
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
            if dataset in cache:
                outcome = cache[dataset]
                if isinstance(outcome, BaseException):
                    raise outcome
                if isinstance(outcome, PreflightVerdict):
                    # Checked before the run started: recorded once, not shown again.
                    outcome = outcome.report
                    self._deposit_quality_summary(node_name, "contract", outcome, dataset)
                    cache[dataset] = outcome
                reports.append(outcome)
                continue
            single = {k: v for k, v in block.items() if k != "gate"}
            if "gate" in block:
                single["sanity_gate"] = block["gate"]
            single["input_index"] = keys.index(dataset)
            try:
                report = self._run_single_sanity(
                    dfs,
                    {**node_config, "sanity_checks": single},
                    node_name,
                    None,
                    pipeline_name,
                    phase="contract",
                    dataset=dataset,
                )
            except Exception as e:
                cache[dataset] = e
                raise
            cache[dataset] = report
            if report is not None:
                reports.append(report)
        return reports or None

    def _contract_cache(self) -> Dict[str, Any]:
        """Per-run verdicts of dataset contracts, keyed by dataset."""
        return contract_cache(self.context)

    def _run_single_sanity(
        self,
        dfs: List[Any],
        node_config: Dict[str, Any],
        node_name: str,
        pipeline_type: Optional[str] = None,
        pipeline_name: Optional[str] = None,
        phase: str = "sanity",
        dataset: Optional[str] = None,
    ) -> Optional[QualityReport]:
        sanity_config = node_config.get("sanity_checks")
        if sanity_config is None and pipeline_type == "ml" and self._ml_default_sanity_enabled():
            sanity_config = self.DEFAULT_ML_SANITY_CONFIG
            node_config = {**node_config, "sanity_checks": sanity_config}
            logger.info(
                "Node '{}': applying default ML input checks ({}). Disable with "
                "input_checks: {{<input>: {{enabled: false}}}} on the node, or "
                "settings.ml_default_sanity_checks: false.",
                node_name,
                ", ".join(str(check) for check in sanity_config["checks"]),
            )
        if not sanity_config or not sanity_config.get("enabled", True):
            return None

        profiles = self._load_quality_profiles()
        runner = SanityPhaseRunner(
            fail_fast=sanity_config.get("fail_fast", True), profiles=profiles
        )
        run_kwargs = {"pipeline_name": pipeline_name} if pipeline_name else {}
        try:
            report = runner.run_node_checks(dfs, node_config, node_name, **run_kwargs)
        except Exception as e:
            render_blocked_report(e)
            raise

        QualityReporter().render_report(report)

        self._deposit_quality_summary(node_name, phase, report, dataset)

        # A node that declared a sanity_gate has already been judged by it inside
        # the runner: a blocking verdict raised QualityGateBlocked and never got
        # here, and reaching this line means the gate passed the node or was set
        # to warn_only. Failing it now would overrule the gate's own decision —
        # `warn_only` in particular means "log this and carry on", and this line
        # turned it into a hard node failure.
        gate_decided = bool(getattr(report, "gate_decided", False))
        if not gate_decided and not report.passed and sanity_config.get("fail_fast", True):
            raise SanityCheckFailedError(node_name, report.errors_count)

        return report

    def run_dq_checks(
        self,
        result_df: Any,
        node_config: Dict[str, Any],
        node_name: str,
        context_dfs: Optional[Dict[str, Any]] = None,
        pipeline_name: Optional[str] = None,
    ) -> Optional[Any]:
        """Run data quality checks on node output if configured."""
        dq_config = node_config.get("data_quality")
        if not dq_config or not dq_config.get("enabled", True):
            return None

        if result_df is None:
            logger.debug(f"Skipping DQ checks for '{node_name}': result_df is None")
            return None

        try:
            from ducta.check import ValidationPhaseRunner

            profiles = self._load_quality_profiles()
            _global_gate_cfg = self.settings.quality.get("gate")
            runner = ValidationPhaseRunner(
                context=self.context,
                fail_fast=dq_config.get("fail_fast", False),
                profiles=profiles,
                global_gate_config=_global_gate_cfg,
            )

            dataset_name = dq_config.get("dataset_name", node_name)
            # Default to the execution's own run id (the ledger's `_run_id`,
            # the same value the API surfaces as `certificate_run_id`) so every
            # node's data-quality report in one pipeline run shares one run_id.
            # Without this, ValidationPhaseRunner.run() (ducta/check/engine.py)
            # mints a fresh random id per node when none is given, so nothing
            # ever ties a node's persisted report back to the execution that
            # produced it — QualityService.get_score(run_id=<execution id>)
            # (used by the "Quality" action in Execution History) could never
            # find any report, since no report was ever saved under that id.
            run_id = dq_config.get("run_id") or self._ledger.run_id

            run_kwargs = {"pipeline_name": pipeline_name} if pipeline_name else {}
            report = runner.run(
                dataset_name=dataset_name,
                df=result_df,
                config=dq_config,
                context_datasets=context_dfs,
                run_id=run_id,
                **run_kwargs,
            )

            reporter = QualityReporter()
            reporter.render_report(report)

            if not report.passed:
                # Reached only when nothing failed the node: errors with no gate raise in
                # the runner, so what failed here is warnings, or errors a gate let through.
                failed = [r for r in report.results if not r.passed]
                errors = sum(1 for r in failed if r.is_error)
                why = (
                    f"{errors} of them error(s) the quality gate lets through"
                    if errors
                    else "warning severity only"
                )
                logger.warning(
                    f"Data quality: {len(failed)} failed check(s) for '{dataset_name}' "
                    f"(run {report.run_id}), {why}; continuing."
                )

            self._deposit_quality_summary(node_name, "data_quality", report)
            return report

        except Exception as e:
            from ducta.check import QualityChecksFailed
            from ducta.check.core import QualityConfigError, QualityEngineError, QualityGateBlocked

            if isinstance(e, (QualityGateBlocked, QualityChecksFailed)):
                render_blocked_report(e)
                self._deposit_quality_abort(node_name, "data_quality", e)
                raise
            # A wrong config (`severity: warnig`, a broken gate, an unknown profile) or
            # an output the checks cannot read means no check ran. Returning None here
            # let the node finish as a success with nothing checked, so these fail it
            # whatever `fail_fast` says; `fail_fast` only governs the checks' verdicts.
            if isinstance(e, (QualityConfigError, QualityEngineError)):
                logger.error(f"Data quality for node '{node_name}' could not run: {e}")
                self._deposit_quality_abort(node_name, "data_quality", e)
                raise
            logger.error(f"Data quality check execution failed for node '{node_name}': {e}")
            if dq_config.get("fail_fast", False):
                self._deposit_quality_abort(node_name, "data_quality", e)
                raise
            return None

    def _create_quality_output_config(
        self, config_dict: Dict[str, Any]
    ) -> Optional[QualityOutputConfig]:
        """Create QualityOutputConfig from node configuration dictionary."""
        if not config_dict:
            return None

        if not config_dict.get("enabled", False):
            return None

        try:
            return QualityOutputConfig(
                enabled=config_dict.get("enabled", False),
                format=config_dict.get("format", "parquet"),
                write_mode=config_dict.get("write_mode", "overwrite"),
                partition_by=config_dict.get("partition_by"),
                per_node=config_dict.get("per_node", True),
                global_summary=config_dict.get("global_summary", False),
                base_path=config_dict.get("base_path"),
            )
        except Exception as e:  # noqa: BLE001 — logged: quality profiles are optional
            logger.error(f"Failed to create quality output config: {e}")
            return None

    def persist_report(
        self,
        report: Any,
        report_type: str,
        config_key: str,
        node_name: str,
        node_config: Dict[str, Any],
        ml_info: Dict[str, Any],
        pipeline_name: Optional[str] = None,
    ) -> None:
        """Persist quality report and register output path."""
        if isinstance(report, list):
            # One report per dataset contract.
            for single in report:
                self.persist_report(
                    single,
                    report_type,
                    config_key,
                    node_name,
                    node_config,
                    ml_info,
                    pipeline_name=pipeline_name,
                )
            return
        if not report or not self.quality_output_manager:
            return
        try:
            config_dict = node_config.get(config_key, {}).get("output", {})
            if not config_dict:
                global_quality = self.settings.quality
                global_output = global_quality.get("output", {})
                if not global_output or not global_quality.get("enabled", False):
                    return
                config_dict = {**global_output, "enabled": True}
            output_config = self._create_quality_output_config(config_dict)
            if not output_config:
                return
            persist_kwargs = {"pipeline_name": pipeline_name} if pipeline_name else {}
            output_path = self.quality_output_manager.persist_quality_report(
                report=report,
                node_name=node_name,
                # The run's own id, the one its reports, history and certificate
                # carry, so the export joins them.
                run_id=report.run_id or self._ledger.run_id or f"run_{int(time.time())}",
                config=output_config,
                report_type=report_type,
                **persist_kwargs,
            )
            if output_path and self.context and hasattr(self.context, "add_quality_output_path"):
                self.context.add_quality_output_path(output_path)
        except Exception as e:  # noqa: BLE001 — logged: quality profiles are optional
            logger.error(f"Failed to persist {report_type} report for node {node_name}: {e}")
