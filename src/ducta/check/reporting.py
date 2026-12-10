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

# How a quality report is shown in the console when the run's reporter does not
# show it its own way (the CLI's compact view does).

from typing import Any, Callable, List

from loguru import logger  # type: ignore
from rich.console import Console
from rich.table import Table

from ducta.check.core import CheckSeverity, QualityReport
from ducta.reporting import RunReporter, get_reporter


def _status(passed: bool) -> str:
    return f"[{'green' if passed else 'red'}]{'✓ PASS' if passed else '✗ FAIL'}[/]"


class QualityReporter:
    """Prints quality reports as tables."""

    @staticmethod
    def _reported(show: Callable[[RunReporter], bool]) -> bool:
        """Whether the run's reporter showed it its own way."""
        try:
            return show(get_reporter())
        except Exception:  # noqa: BLE001 — presentation must never break a check
            return False

    def render_report(self, report: QualityReport, verbose: bool = False) -> None:
        if not report:
            logger.warning("No quality report to render")
            return
        if self._reported(lambda reporter: reporter.quality_report(report)):
            return
        console = Console()
        table = Table(title=f"Quality Check Report: {report.dataset_name}")
        for name, style in (
            ("Check", "cyan"),
            ("Status", "magenta"),
            ("Severity", "yellow"),
            ("Message", "white"),
        ):
            table.add_column(name, style=style)
        for r in report.results:
            colour = "red" if r.severity == CheckSeverity.ERROR else "yellow"
            table.add_row(
                r.check_name, _status(r.passed), f"[{colour}]{r.severity.value}[/]", r.message[:80]
            )
        console.print(table)
        console.print(
            f"[{'green' if report.passed else 'red'}]Overall: {'PASS' if report.passed else 'FAIL'} "
            f"({report.errors_count} errors, {report.warnings_count} warnings) "
            f"in {report.elapsed_seconds:.2f}s[/]"
        )
        if verbose:
            for r in report.results:
                if r.details:
                    console.print(f"  {r.check_name}: {r.details}")

    def render_summary(self, reports: List[QualityReport], verbose: bool = False) -> None:
        if not reports:
            logger.warning("No quality reports to render")
            return
        if self._reported(lambda reporter: reporter.quality_summary(reports)):
            return
        passed = sum(1 for r in reports if r.passed)
        console = Console()
        table = Table(title="Quality Check Summary")
        for name, style in (
            ("Dataset", "cyan"),
            ("Status", "magenta"),
            ("Errors", "red"),
            ("Warnings", "yellow"),
            ("Checks", "blue"),
        ):
            table.add_column(name, style=style)
        for r in reports:
            table.add_row(
                r.dataset_name,
                _status(r.passed),
                str(r.errors_count),
                str(r.warnings_count),
                str(r.checks_count),
            )
        console.print(table)
        console.print(
            f"{'[green]ALL PASSED[/green]' if len(reports) == passed else '[red]SOME FAILED[/red]'}"
            f" - {passed}/{len(reports)} datasets passed "
            f"({sum(r.errors_count for r in reports)} total errors, "
            f"{sum(r.warnings_count for r in reports)} total warnings)"
        )
        if verbose:
            for r in reports:
                for res in r.results:
                    if not res.passed:
                        console.print(f"  {r.dataset_name}.{res.check_name}: {res.message}")

    def render_pipeline_summary(
        self, reports: Any, show_details: bool = False, verbose: bool = False
    ) -> None:
        """:meth:`render_summary` for a ``{node: report}`` dict or a list of reports."""
        if isinstance(reports, dict):
            reports = list(reports.values())
        if not isinstance(reports, list):
            logger.warning(f"Unsupported reports type for summary: {type(reports)}")
            return
        self.render_summary(reports, verbose=show_details or verbose)
