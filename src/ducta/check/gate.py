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

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger  # type: ignore

from ducta.check.core import CheckSeverity, QualityConfigError, QualityReport


class GateAction(str, Enum):
    PASS = "pass"
    WARN = "warn"
    BLOCK = "block"


class GateBehavior(str, Enum):
    """What happens to the pipeline when a gate blocks a node."""

    SKIP_DOWNSTREAM = "skip_downstream"
    STOP_ALL = "stop_all"
    WARN_ONLY = "warn_only"


@dataclass
class GateResult:
    gate_name: str
    passed: bool
    score: float
    action: GateAction
    triggered_rules: List[str] = field(default_factory=list)
    dataset_name: str = ""
    run_id: Optional[str] = None
    behavior: GateBehavior = GateBehavior.SKIP_DOWNSTREAM
    evaluated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    #: The checks of the report that did not pass. A blocked run keeps them after the
    #: report is gone: a pipeline's ``retrain:`` reacts to them.
    failed_checks: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gate_name": self.gate_name,
            "passed": self.passed,
            "score": self.score,
            "action": self.action.value,
            "triggered_rules": self.triggered_rules,
            "dataset_name": self.dataset_name,
            "run_id": self.run_id,
            "behavior": self.behavior.value,
            "evaluated_at": self.evaluated_at,
        }


def _limits(cfg: Dict[str, Any], gate_name: str) -> Tuple[int, int, float, float]:
    """``(max_errors, max_warnings, min_pass_rate, score_threshold)`` of a gate config.

    Each is independent and off by default except ``max_errors: 0``: the
    out-of-the-box gate means exactly one thing, any ERROR blocks. A malformed
    value (``max_errors: null``) is a QualityConfigError: a declared gate fails
    closed, it never passes silently.
    """
    try:
        return (
            int(cfg.get("max_errors", 0)),
            int(cfg.get("max_warnings", -1)),
            float(cfg.get("min_pass_rate", 0.0)),
            float(cfg.get("score_threshold", 0.0)),
        )
    except (TypeError, ValueError) as e:
        raise QualityConfigError(
            f"Invalid quality gate config for '{gate_name}': {e}. "
            "'max_errors'/'max_warnings' must be integers, "
            "'min_pass_rate'/'score_threshold' must be numbers."
        ) from e


def _behavior(cfg: Dict[str, Any], gate_name: str) -> GateBehavior:
    """The gate's ``behavior``; an unknown one falls back to ``skip_downstream``."""
    raw = str(cfg.get("behavior", GateBehavior.SKIP_DOWNSTREAM.value))
    try:
        return GateBehavior(raw)
    except ValueError:
        logger.warning(
            "Unknown gate behavior '{}' for gate '{}'; falling back to '{}'. "
            "Valid values: skip_downstream, stop_all, warn_only.",
            raw,
            gate_name,
            GateBehavior.SKIP_DOWNSTREAM.value,
        )
        return GateBehavior.SKIP_DOWNSTREAM


def _broken_rules(
    report: QualityReport,
    score: float,
    limits: Tuple[int, int, float, float],
    required_checks: List[str],
) -> List[Tuple[str, bool]]:
    """Each rule the report breaks, in order, with whether it blocks (else it warns)."""
    max_errors, max_warnings, min_pass_rate, score_threshold = limits
    broken: List[Tuple[str, bool]] = []
    errors, warnings = report.errors_count, report.warnings_count
    if max_errors >= 0 and errors > max_errors:
        broken.append((f"{errors} ERROR failure(s) exceed max_errors {max_errors}", True))
    if max_warnings >= 0 and warnings > max_warnings:
        broken.append((f"{warnings} WARNING failure(s) exceed max_warnings {max_warnings}", False))
    if min_pass_rate > 0 and report.results:
        pass_rate = sum(1 for r in report.results if r.passed) / len(report.results)
        if pass_rate < min_pass_rate:
            broken.append((f"Pass rate {pass_rate:.4f} below min_pass_rate {min_pass_rate}", True))
    if score_threshold > 0 and score < score_threshold:
        broken.append((f"Score {score:.4f} below score_threshold {score_threshold}", True))
    # A required check must pass; one that did not run also blocks.
    outcome = {r.check_name: r.passed for r in report.results}
    for check_name in required_checks:
        if check_name not in outcome:
            broken.append((f"Required check '{check_name}' did not run", True))
        elif not outcome[check_name]:
            broken.append((f"Required check '{check_name}' failed", True))
    return broken


class QualityGateEvaluator:
    """Evaluates quality gates based on report scores and thresholds."""

    @staticmethod
    def compute_score(report: QualityReport, weights: Dict[str, float]) -> float:
        """Compute a weighted quality score from a report."""
        if not report.results:
            return 1.0

        total_weight = 0.0
        weighted_sum = 0.0

        for res in report.results:
            w = weights.get(res.check_name, 1.0)
            total_weight += w
            if res.passed:
                weighted_sum += w
            elif res.severity == CheckSeverity.WARNING:
                # Warnings contribute 50% of their weight to the score
                weighted_sum += w * 0.5

        return weighted_sum / total_weight if total_weight > 0 else 1.0

    @classmethod
    def from_config(
        cls,
        report: QualityReport,
        node_gate_cfg: Optional[Dict[str, Any]] = None,
        global_gate_cfg: Optional[Dict[str, Any]] = None,
    ) -> Optional[GateResult]:
        """The gate's decision on *report*: the node's config over the global one."""
        cfg = (global_gate_cfg or {}).copy()
        if node_gate_cfg and isinstance(node_gate_cfg, dict):
            cfg.update(node_gate_cfg)

        if not cfg or not cfg.get("enabled", True):
            return None

        gate_name = cfg.get("gate_name") or cfg.get("name") or "quality_gate"
        score = cls.compute_score(report, cfg.get("score_weights") or {})
        broken = _broken_rules(
            report, score, _limits(cfg, gate_name), cfg.get("required_checks") or []
        )
        blocks = [rule for rule, blocking in broken if blocking]
        passed = not blocks
        action = GateAction.BLOCK if blocks else GateAction.WARN if broken else GateAction.PASS
        triggered = [rule for rule, _ in broken]
        behavior = _behavior(cfg, gate_name)

        return GateResult(
            gate_name=gate_name,
            passed=passed,
            score=score,
            action=action,
            triggered_rules=triggered,
            dataset_name=report.dataset_name,
            run_id=report.run_id,
            behavior=behavior,
            failed_checks=sorted({r.check_name for r in report.results if not r.passed}),
        )


def score_and_gate(
    report: QualityReport,
    node_gate_cfg: Optional[Dict[str, Any]] = None,
    global_gate_cfg: Optional[Dict[str, Any]] = None,
) -> Optional[GateResult]:
    """Score *report* and decide its gate: the one place both quality phases do it.

    The score weighs each check by the gate's ``score_weights`` (the node's over the
    global ones; none: every check weighs 1). A gate that is declared and enabled is
    evaluated, marks the report as decided by it and is returned; otherwise ``None``.
    A gate that cannot be evaluated raises: the node fails closed.
    """
    merged = dict(global_gate_cfg or {})
    if isinstance(node_gate_cfg, dict):
        merged.update(node_gate_cfg)
    report.score = QualityGateEvaluator.compute_score(report, merged.get("score_weights") or {})
    result = QualityGateEvaluator.from_config(
        report, node_gate_cfg=node_gate_cfg, global_gate_cfg=global_gate_cfg
    )
    if result is not None:
        report.score = result.score
        report.gate_decided = True
    return result
