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

``retrain:`` after a scoring run: start the training pipeline when its checks ask for it.
A mixin of :class:`~ducta.core.executors.facade.PipelineExecutor`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Set

from loguru import logger  # type: ignore

from ducta.core.context_utils import get_context_value, set_context_value
from ducta.core.executors._executor_state import _ExecutorState
from ducta.core.ledger import RUN_ID_ATTR


class _RetrainMixin(_ExecutorState):
    """What ``retrain:`` does after a scoring run: start the training pipeline when its checks say so."""

    def _maybe_retrain(
        self,
        pipeline_name: str,
        pipeline: Dict[str, Any],
        run_id: str,
        failed_checks: Set[str],
        hyperparams: Optional[Dict[str, Any]],
        start_date: Optional[str],
        end_date: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        """Run the pipeline's ``retrain:`` target when one of its ``when`` checks failed.

        Not for a reproduction, a sample run or a sweep/search trial (they must not
        change the models in production), nor within ``cooldown`` of the target's last
        successful run. The new model reaches production only through
        ``settings.mlops.promotion_policy``.
        """
        spec = pipeline.get("retrain")
        if not isinstance(spec, dict) or not spec.get("run"):
            return None
        target = str(spec["run"])
        due = sorted(failed_checks & set(spec.get("when") or ["prediction_drift"]))
        if not due:
            return None
        trial = isinstance(hyperparams, dict) and "sweep_index" in hyperparams
        if (
            getattr(self.context, "reproduction_of", None)
            or getattr(self.context, "sample_rows", None)
            or trial
        ):
            logger.info("'{}' failed {}; no retrain from this run", pipeline_name, due)
            return {"pipeline": target, "checks": due, "skipped": "not a production run"}
        cooldown = spec.get("cooldown")
        if cooldown:
            from ducta.setting.project.schema import duration_seconds

            last = self._last_training_age_seconds(target)
            if last is not None and last < duration_seconds(cooldown):
                logger.info(
                    "'{}' failed {}; '{}' last trained {:.0f}s ago, within its {} "
                    "cooldown — not retraining",
                    pipeline_name,
                    due,
                    target,
                    last,
                    cooldown,
                )
                return {"pipeline": target, "checks": due, "skipped": f"cooldown {cooldown}"}
        logger.warning("'{}' failed {} — running '{}' (retrain)", pipeline_name, due, target)
        # Read by the certificate of the run it starts (core.certificate._triggered_by).
        setattr(
            self.context,
            "triggered_by",
            {"run_id": run_id, "pipeline": pipeline_name, "checks": due},
        )
        # The training run stamps its own run id on the shared context; the API links
        # the execution's certificate from it, so the scoring run's id is put back after.
        own_run_id = get_context_value(self.context, RUN_ID_ATTR)
        try:
            run = self.run_pipeline(pipeline_name=target, start_date=start_date, end_date=end_date)
            outcome: Dict[str, Any] = {"run_id": run.run_id, "status": run.status.value}
        except Exception as error:  # noqa: BLE001 — reported on the scoring run's result
            failed_run = getattr(error, "run_result", None)
            outcome = {
                "run_id": getattr(failed_run, "run_id", None),
                "status": "failed",
                "error": str(error),
            }
            logger.error("The retrain of '{}' failed: {}", target, error)
        finally:
            setattr(self.context, "triggered_by", None)
            set_context_value(self.context, RUN_ID_ATTR, own_run_id)
        return {"pipeline": target, "checks": due, **outcome}

    def _last_training_age_seconds(self, pipeline_name: str) -> Optional[float]:
        """Seconds since *pipeline_name* last trained, from its certificates.

        A successful run counts, and so does any run a retrain started, whatever its
        outcome: a retrain whose model the promotion policy refused (or that failed)
        counted for nothing, and every scoring run after it retrained again.
        """
        from datetime import datetime, timezone

        from ducta.core.certificate import iter_certificate_dirs, load_certificate

        newest: Optional[datetime] = None
        base = Path(self.settings.run_certificate_dir)
        for _run_id, run_dir in iter_certificate_dirs(base):
            try:
                cert = load_certificate(run_dir / "certificate.json")
            except Exception:  # noqa: BLE001 — an unreadable certificate is not a run
                continue
            if cert.get("pipeline") != pipeline_name:
                continue
            if cert.get("status") != "success" and not cert.get("triggered_by"):
                continue
            if cert.get("reproduction_of"):
                continue
            try:
                ended = datetime.fromisoformat(str(cert.get("ended_at")))
            except ValueError:
                continue
            if ended.tzinfo is None:
                ended = ended.replace(tzinfo=timezone.utc)
            newest = ended if newest is None or ended > newest else newest
        if newest is None:
            return None
        return (datetime.now(timezone.utc) - newest).total_seconds()
