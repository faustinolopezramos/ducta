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

# The per-check export of quality reports (``settings.quality.output.enabled``):
# one row per check, for a dashboard or an audit, written as a dataset below the
# environment's quality folder with the run's own id.

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger

from ducta.check.core import QualityReport
from ducta.check.storage import (
    DEFAULT_PIPELINE_NAME,
    _sanitize_dataset_name,
    _sanitize_run_id,
    quality_root,
)
from ducta.gate.constants import is_cloud_path, join_cloud_path
from ducta.gate.factories import WriterFactory

#: Folder, below the quality root, the per-check export goes in.
EXPORT_DIR_NAME = "_export"


def _join(base: str, *parts: str) -> str:
    """*base*/*parts*, keeping a cloud URI's ``scheme://``."""
    if is_cloud_path(str(base)):
        return join_cloud_path(str(base), *parts)
    return str(Path(base, *parts))


def report_records(report: QualityReport) -> List[Dict[str, Any]]:
    """One row per check of *report*, its details as JSON text."""
    written_at = datetime.now(timezone.utc).isoformat()
    return [
        {
            "run_id": report.run_id or "unknown",
            "dataset_name": report.dataset_name,
            "check_name": r.check_name,
            "passed": r.passed,
            "severity": r.severity.value,
            "message": r.message,
            "details_json": json.dumps(r.details, default=str),
            "executed_at": r.executed_at,
            "report_created_at": report.created_at,
            "report_timestamp_utc": written_at,
            "workspace_path": report.workspace_path or "unknown",
            "score": report.score,
        }
        for r in report.results
    ]


def _report_frame(report: QualityReport, context: Any) -> Any:
    """*report*'s rows as a Spark DataFrame."""
    spark = getattr(context, "spark", None)
    if spark is None:
        raise ValueError("context must have 'spark' attribute (SparkSession)")
    records = report_records(report)
    if not records:
        return spark.createDataFrame(
            [], schema="run_id STRING, dataset_name STRING, check_name STRING, passed BOOLEAN"
        )
    return spark.createDataFrame(records)


@dataclass
class QualityOutputConfig:
    """Configuration for quality output persistence."""

    enabled: bool = False
    format: str = "parquet"
    write_mode: str = "overwrite"
    partition_by: Optional[List[str]] = None
    base_path: Optional[str] = None  # default: the environment's quality folder
    per_node: bool = True
    global_summary: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "enabled": self.enabled,
            "format": self.format,
            "write_mode": self.write_mode,
            "partition_by": self.partition_by,
            "base_path": self.base_path,
            "per_node": self.per_node,
            "global_summary": self.global_summary,
        }


@dataclass
class QualityOutputPath:
    """Result of quality output persistence."""

    report_type: str  # "sanity", "dq", "gate"
    node_name: str
    run_id: str
    output_path: str
    format: str
    rows_written: int
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary."""
        return {
            "report_type": self.report_type,
            "node_name": self.node_name,
            "run_id": self.run_id,
            "output_path": self.output_path,
            "format": self.format,
            "rows_written": self.rows_written,
            "timestamp": self.timestamp,
        }


class QualityOutputManager:
    def __init__(self, context: Any):
        self.context = context
        self.writer_factory = WriterFactory(context)

    def persist_quality_report(
        self,
        report: QualityReport,
        node_name: str,
        run_id: str,
        config: QualityOutputConfig,
        report_type: str = "dq",
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> Optional[QualityOutputPath]:
        return self._persist(
            _report_frame(report, self.context),
            node_name,
            run_id,
            config,
            report_type,
            pipeline_name,
        )

    def _persist(
        self,
        spark_df: Any,
        node_name: str,
        run_id: str,
        config: QualityOutputConfig,
        report_type: str,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> Optional[QualityOutputPath]:
        if not config.enabled:
            return None
        try:
            output_path = self._resolve_output_path(
                config.base_path, node_name, run_id, report_type, pipeline_name
            )
            rows = self._write_dataframe(
                spark_df,
                output_path,
                format=config.format,
                write_mode=config.write_mode,
                partition_by=config.partition_by,
            )
            logger.info(
                f"Persisted {report_type} report for node '{node_name}' to {output_path} ({rows} rows)"
            )
            return QualityOutputPath(
                report_type=report_type,
                node_name=node_name,
                run_id=run_id,
                output_path=output_path,
                format=config.format,
                rows_written=rows,
            )
        except Exception as e:
            logger.error(f"Failed to persist {report_type} report: {e}")
            raise

    def _write_dataframe(
        self, spark_df, output_path, format=None, write_mode=None, partition_by=None
    ):  # noqa: A002
        fmt = format
        rows = spark_df.count()
        writer = self.writer_factory.get_handler(fmt)
        writer.write(
            spark_df,
            output_path,
            {
                "mode": write_mode,
                "format": fmt.lower(),
                **(partition_by and {"partitionBy": partition_by} or {}),
            },
        )
        return rows

    def summary_path(self, base_path: Optional[str], pipeline_name: str, run_id: str) -> str:
        """Where a run's global quality summary goes, next to its reports (no extension).

        ``<base>/global_summary/<pipeline>/<run_id>``: one file per run, so a run
        never overwrites another's summary.
        """
        return _join(
            quality_root(self.context, base_path),
            "global_summary",
            _sanitize_dataset_name(pipeline_name),
            _sanitize_run_id(run_id),
        )

    def _resolve_output_path(
        self,
        base_path: Optional[str],
        node_name: str,
        run_id: str,
        report_type: str,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> str:
        # Each identifier-derived component is sanitized so none can escape the
        # quality folder via "/" or "..".
        safe_report_type = _sanitize_dataset_name(report_type)
        safe_pipeline_name = _sanitize_dataset_name(pipeline_name)
        safe_node_name = _sanitize_dataset_name(node_name)
        safe_run_id = _sanitize_run_id(run_id)
        return _join(
            quality_root(self.context, base_path),
            EXPORT_DIR_NAME,
            safe_report_type,
            safe_pipeline_name,
            safe_node_name,
            safe_run_id,
        )
