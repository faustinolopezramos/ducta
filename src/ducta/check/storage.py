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
import os
import re
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional, cast

from loguru import logger  # type: ignore

from ducta.fsio import atomic_write_text
from ducta.locking import exclusive_lock

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

#: Bucket used for reports/history/baselines that don't belong to any real
#: pipeline execution (e.g. QualityService.run_checks against a standalone
#: file). Keeps every StorageBackend path shaped the same
#: ({root}/{pipeline_name}/{dataset_name}/...) with no special-cased branch.
DEFAULT_PIPELINE_NAME = "_adhoc"

#: Most entries a dataset's history keeps; the oldest are dropped past it. The
#: history is read whole on every run and, outside JSON, rewritten whole on every
#: append, so unbounded it grew the cost of each run forever. Trends show the last
#: 20 runs, and the advisor and incremental_volume need far fewer than this.
HISTORY_MAX_ENTRIES = 1000

#: Folder, under ``<paths.output>/<env>``, that holds every quality artefact.
QUALITY_DIR_NAME = "quality"


def quality_settings(context: Any) -> Dict[str, Any]:
    """``settings.quality.output`` of *context* (``{}`` when not set)."""
    settings = getattr(context, "global_config", None) or {}
    quality = settings.get("quality") if isinstance(settings, dict) else None
    output = quality.get("output") if isinstance(quality, dict) else None
    return output if isinstance(output, dict) else {}


def quality_root(context: Any, base_path: Optional[str] = None) -> str:
    """The folder every quality artefact of *context*'s environment goes under.

    *base_path* (a node's own ``output.base_path``), else
    ``settings.quality.output.base_path``, else ``<paths.output>/<env>/quality``.
    Reports, history, baseline, the per-check export and the run summary all live
    below it, so one environment's quality is in one place.
    """
    settings = getattr(context, "global_config", None) or {}
    settings = settings if isinstance(settings, dict) else {}
    base_path = base_path or quality_settings(context).get("base_path")
    if base_path and "${" in str(base_path):
        from ducta.setting.interpolator import VariableInterpolator

        base_path = VariableInterpolator.interpolate(str(base_path), settings)
    if base_path:
        return str(base_path)
    output = settings.get("output_path") or getattr(context, "output_path", None)
    if not output:
        from ducta.check.core import QualityConfigError

        raise QualityConfigError(
            "Quality reports need a place to go: set paths.output (or "
            "settings.quality.output.base_path)."
        )
    env = settings.get("environment", "base")
    from ducta.gate.constants import is_cloud_path

    if is_cloud_path(str(output)):
        # pathlib would collapse "s3://bucket" to "s3:/bucket"
        return f"{str(output).rstrip('/')}/{env}/{QUALITY_DIR_NAME}"
    return str(Path(output) / env / QUALITY_DIR_NAME)


def _write_json_atomic(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, default=str))


def _read_json_tolerant(path: Path) -> Optional[Any]:
    """``_read_json_safe``, but an unreadable (torn or corrupt) file counts as absent.

    History and baselines are rebuilt from the next run, so a file left half-written by a
    killed process must not fail every later run until someone deletes it by hand.
    """
    try:
        return _read_json_safe(path)
    except ValueError as e:  # json.JSONDecodeError is a ValueError
        logger.warning("Ignoring unreadable quality file {}: {}", path, e)
        return None


def _quarantine(path: Path) -> None:
    """Move an unreadable file aside (kept for inspection) so the next write can start clean."""
    aside = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
    try:
        os.replace(path, aside)
        logger.warning("Moved unreadable {} to {}", path, aside)
    except OSError as e:
        logger.warning("Could not move unreadable {} aside: {}", path, e)


def _append_json_history(path: Path, metric_entry: Any) -> None:
    """Append *metric_entry* to the JSON history array at *path*.

    Serialised on a sidecar lock file, because the history itself is replaced atomically
    (temp file + ``os.replace``): rewriting it in place left a truncated file if the
    process died or the disk filled mid-write, and every later run then failed reading
    it. A history that is already unreadable is moved aside, not extended. Errors
    propagate, so the caller can report them in ``persistence_warnings``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a+") as lock_file:
        with exclusive_lock(lock_file):
            history = _read_json_tolerant(path) if path.exists() else []
            if history is None or not isinstance(history, list):
                if path.exists():
                    _quarantine(path)
                history = []
            history.append(metric_entry)
            _write_json_atomic(path, history[-HISTORY_MAX_ENTRIES:])


#: History keys holding a nested value; a table format keeps them as JSON text.
_NESTED_HISTORY_KEYS = ("metrics", "failed_checks")


def _encode_history_entry(entry: Any) -> Any:
    """*entry* with its nested values as JSON text, and always present.

    A history kept as a table has one schema for every row: entries written before a
    key existed get it (empty), so Spark infers one type for the column, and a nested
    dict is stored as text, as the baseline stores its metrics.
    """
    if not isinstance(entry, dict):
        return entry
    encoded = dict(entry)
    for key in _NESTED_HISTORY_KEYS:
        value = encoded.get(key)
        if not isinstance(value, str):
            encoded[key] = json.dumps(value if value is not None else {}, default=str)
    return encoded


def _decode_history_entry(entry: Any) -> Any:
    if not isinstance(entry, dict):
        return entry
    decoded = dict(entry)
    for key in _NESTED_HISTORY_KEYS:
        value = decoded.get(key)
        if isinstance(value, str):
            try:
                decoded[key] = json.loads(value)
            except ValueError:
                decoded[key] = {}
    return decoded


def _read_json_safe(path: Path) -> Optional[Any]:
    if not path.exists():
        logger.debug(f"JSON file not found: {path}")
        return None
    content = path.read_text(encoding="utf-8")
    return json.loads(content) if content else None


def _is_not_found(error: BaseException) -> bool:
    """Whether a reader failed because nothing is stored there yet."""
    if isinstance(error, FileNotFoundError):
        return True
    text = str(error)
    return any(
        marker in text
        for marker in ("PATH_NOT_FOUND", "Path does not exist", "is not a Delta table")
    )


_SAFE_RUN_ID_RE = re.compile(r"^[\w\-]+\Z")


def _sanitize_run_id(run_id: str) -> str:
    safe = Path(run_id).name
    if not safe or safe in (".", "..") or not _SAFE_RUN_ID_RE.match(safe):
        raise ValueError(
            f"Invalid run_id {run_id!r}: must contain only word characters and hyphens"
        )
    return safe


def _sanitize_dataset_name(dataset_name: str) -> str:
    """*dataset_name* as one safe folder name.

    ``Path(name).name`` kept only the last part, so ``raw/orders`` and ``gold/orders``
    shared one folder — one baseline, one history. The parts are now joined with
    ``__`` (``raw__orders``); empty, ``.`` and ``..`` parts are still dropped, so a
    name cannot climb out of the quality folder.
    """
    parts = [part for part in re.split(r"[\\/]", str(dataset_name)) if part not in ("", ".", "..")]
    if not parts:
        raise ValueError(f"Invalid dataset_name: {dataset_name!r}")
    return "__".join(parts)


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------


class StorageBackend(ABC):
    """Persists sanity/data-quality reports, baselines, and history.

    Every dataset is scoped under ``pipeline_name`` (default
    :data:`DEFAULT_PIPELINE_NAME`) so that two different pipelines with a node
    of the same name never share/overwrite each other's reports, baseline, or
    history — mirrors the ``{pipeline_name}/{node_name}/...`` scoping already
    used for streaming checkpoints (``ducta.stream.checkpoints``).
    """

    @abstractmethod
    def save_report(
        self,
        report: Dict[str, Any],
        run_id: str,
        dataset_name: str,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> None: ...

    @abstractmethod
    def load_report(
        self, run_id: str, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> Optional[Dict[str, Any]]: ...

    @abstractmethod
    def save_baseline(
        self,
        baseline: Dict[str, Any],
        dataset_name: str,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> None: ...

    @abstractmethod
    def load_baseline(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> Optional[Dict[str, Any]]: ...

    @abstractmethod
    def save_history(
        self,
        history: List[Dict[str, Any]],
        dataset_name: str,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> None: ...

    @abstractmethod
    def load_history(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> Optional[List[Dict[str, Any]]]: ...

    @abstractmethod
    def append_history(
        self,
        dataset_name: str,
        metric_entry: Dict[str, Any],
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> None: ...

    @abstractmethod
    def save_gate_result(
        self,
        gate_result: Dict[str, Any],
        run_id: str,
        dataset_name: str,
        pipeline_name: str = DEFAULT_PIPELINE_NAME,
    ) -> None: ...

    @abstractmethod
    def load_gate_result(
        self, run_id: str, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> Optional[Dict[str, Any]]: ...

    def load_score_trend(
        self, dataset_name: str, last_n: int = 20, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> List[float]:
        history = self.load_history(dataset_name, pipeline_name) or []
        scores = [float(e["score"]) for e in history if isinstance(e.get("score"), (int, float))]
        return scores[-last_n:]

    # Concrete with a safe default (empty/False) rather than abstract: every
    # backend in this codebase now implements these directly, but a default
    # keeps a hypothetical third backend from crashing with AttributeError
    # instead of just reporting "nothing found" — matching load_score_trend's
    # own precedent above.
    def list_reports(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> List[str]:
        return []

    def list_reports_by_recency(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> List[str]:
        """Like list_reports(), but ordered most-recent-first.

        run_id is an opaque identifier (a random UUID fragment, not a
        timestamp), so callers that want "the latest report" must not sort
        list_reports()'s output lexicographically. Concrete backends that
        persist to a local filesystem override this with a real
        mtime-based sort; this default falls back to list_reports()'s own
        (unspecified) order for backends that can't determine recency.
        """
        return self.list_reports(dataset_name, pipeline_name)

    def delete_report(
        self, run_id: str, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> bool:
        return False

    def list_datasets(self, pipeline_name: Optional[str] = None) -> List[str]:
        """List datasets with at least one persisted report.

        With *pipeline_name* given, returns plain dataset names within that
        pipeline. With *pipeline_name* omitted, aggregates across every
        pipeline bucket and returns ``"{pipeline_name}/{dataset_name}"``
        qualified names, so callers can't confuse same-named datasets that
        belong to different pipelines.
        """
        return []


# ---------------------------------------------------------------------------
# File-based implementation
# ---------------------------------------------------------------------------


class FileStorageBackend(StorageBackend):
    def __init__(self, workspace_path: str) -> None:
        self.workspace_path = Path(workspace_path)
        self.base_dir = self.workspace_path / ".quality"
        # No eager mkdir here: this backend is constructed on every read-only
        # call (list_datasets, get_summary, ...) via `_resolve_storage`, and
        # creating the directory just to look inside it left an empty
        # `.quality/` behind on every workspace ever queried, even ones that
        # never ran a check. `_dataset_path`/`_reports_dir` still create it
        # (with `parents=True`) the first time something is actually written.

    def _dataset_path(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME, create: bool = True
    ) -> Path:
        # create=False for reads: looking for a report must not leave empty folders.
        safe_pipeline = _sanitize_dataset_name(pipeline_name)
        safe_name = _sanitize_dataset_name(dataset_name)
        p = self.base_dir / safe_pipeline / safe_name
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def _reports_dir(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME, create: bool = True
    ) -> Path:
        p = self._dataset_path(dataset_name, pipeline_name, create) / "reports"
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def save_report(self, report, run_id, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        _write_json_atomic(
            self._reports_dir(dataset_name, pipeline_name) / f"{_sanitize_run_id(run_id)}.json",
            report,
        )

    def load_report(self, run_id, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        return _read_json_safe(
            self._reports_dir(dataset_name, pipeline_name, create=False)
            / f"{_sanitize_run_id(run_id)}.json"
        )

    def save_baseline(self, baseline, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        _write_json_atomic(
            self._dataset_path(dataset_name, pipeline_name) / "baseline.json", baseline
        )

    def load_baseline(self, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        return _read_json_tolerant(
            self._dataset_path(dataset_name, pipeline_name, create=False) / "baseline.json"
        )

    def save_history(self, history, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        _write_json_atomic(
            self._dataset_path(dataset_name, pipeline_name) / "history.json", history
        )

    def load_history(self, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        return _read_json_tolerant(
            self._dataset_path(dataset_name, pipeline_name, create=False) / "history.json"
        )

    def append_history(self, dataset_name, metric_entry, pipeline_name=DEFAULT_PIPELINE_NAME):
        _append_json_history(
            self._dataset_path(dataset_name, pipeline_name) / "history.json", metric_entry
        )

    def save_gate_result(
        self, gate_result, run_id, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME
    ):
        d = self._dataset_path(dataset_name, pipeline_name) / "gate_results"
        d.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(d / f"{_sanitize_run_id(run_id)}.json", gate_result)

    def load_gate_result(self, run_id, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        p = (
            self._dataset_path(dataset_name, pipeline_name, create=False)
            / "gate_results"
            / f"{_sanitize_run_id(run_id)}.json"
        )
        return _read_json_safe(p) if p.exists() else None

    def list_reports(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> List[str]:
        try:
            return [
                f.stem
                for f in self._reports_dir(dataset_name, pipeline_name, create=False).glob("*.json")
            ]
        except Exception:  # noqa: BLE001 — falls back: quality history is best-effort
            return []

    def list_reports_by_recency(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> List[str]:
        try:
            files = sorted(
                self._reports_dir(dataset_name, pipeline_name, create=False).glob("*.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            return [f.stem for f in files]
        except Exception:  # noqa: BLE001 — falls back: quality history is best-effort
            return []

    def delete_report(
        self, run_id: str, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> bool:
        """Delete a stored report. Returns False if it didn't exist."""
        path = (
            self._reports_dir(dataset_name, pipeline_name, create=False)
            / f"{_sanitize_run_id(run_id)}.json"
        )
        if not path.exists():
            return False
        path.unlink()
        return True

    def _list_datasets_in(self, pipeline_dir: Path) -> List[str]:
        return sorted(
            p.name
            for p in pipeline_dir.iterdir()
            if p.is_dir() and (p / "reports").is_dir() and any((p / "reports").glob("*.json"))
        )

    def list_datasets(self, pipeline_name: Optional[str] = None) -> List[str]:
        try:
            if pipeline_name is not None:
                pipeline_dir = self.base_dir / _sanitize_dataset_name(pipeline_name)
                if not pipeline_dir.is_dir():
                    return []
                return self._list_datasets_in(pipeline_dir)

            qualified: List[str] = []
            for pipeline_dir in self.base_dir.iterdir():
                if not pipeline_dir.is_dir():
                    continue
                for dataset_name in self._list_datasets_in(pipeline_dir):
                    qualified.append(f"{pipeline_dir.name}/{dataset_name}")
            return sorted(qualified)
        except Exception:  # noqa: BLE001 — falls back: quality history is best-effort
            return []


# ---------------------------------------------------------------------------
# Context-aware implementation (Spark/Pandas)
# ---------------------------------------------------------------------------


class _CloudPath:
    """A cloud URI (``s3://bucket/x``) that keeps its scheme when parts are joined.

    ``pathlib.Path`` collapses ``s3://bucket/x`` to ``s3:/bucket/x``, which then no longer
    looks like a cloud path and was created as a local directory.
    """

    def __init__(self, uri: str) -> None:
        self._uri = uri.rstrip("/")

    def __truediv__(self, part: Any) -> "_CloudPath":
        return _CloudPath(f"{self._uri}/{str(part).strip('/')}")

    def __str__(self) -> str:
        return self._uri

    def __repr__(self) -> str:
        return f"_CloudPath({self._uri!r})"


class ContextAwareStorageBackend(StorageBackend):
    def __init__(
        self,
        context: Any,
        format: str = "json",
        base_path: Optional[str] = None,
        writer_options: Optional[Dict[str, Any]] = None,
    ) -> None:
        from ducta.gate.base import BaseIO
        from ducta.gate.output import is_cloud_path

        self.context = context
        self.format = format.lower()
        self.writer_options = writer_options or {}
        self._base_io = BaseIO(context)
        self._is_cloud_path = is_cloud_path

        if not base_path:
            output_path = str(self._base_io._ctx_get("output_path") or ".")
            base_path = f"{output_path.rstrip('/')}/quality"

        self._root: Any
        if self._is_cloud_path(str(base_path)):
            if self.format == "json":
                from ducta.check.core import QualityConfigError

                raise QualityConfigError(
                    f"Quality reports in JSON are local files and cannot be written to "
                    f"'{base_path}'. Set quality.output.format to parquet, delta or csv for "
                    "a cloud location, or point quality.output.base_path at a local folder."
                )
            self._root = _CloudPath(str(base_path))
        else:
            self._root = Path(base_path)
            self._base_io._prepare_local_directory(str(self._root))

    def _dataset_dir(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME, create: bool = True
    ) -> Path:
        # create=False for reads: looking for a report must not leave empty folders.
        safe_pipeline = _sanitize_dataset_name(pipeline_name)
        safe = _sanitize_dataset_name(dataset_name)
        p = self._root / safe_pipeline / safe
        if create and not self._is_cloud_path(str(self._root)):
            self._base_io._prepare_local_directory(str(p))
        return cast(Path, p)  # a _CloudPath on cloud storage: it answers like a Path

    def _reports_dir(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME, create: bool = True
    ) -> Path:
        p = self._dataset_dir(dataset_name, pipeline_name, create) / "reports"
        if create and not self._is_cloud_path(str(self._root)):
            self._base_io._prepare_local_directory(str(p))
        return p

    def _to_dataframe(self, data: Any):
        try:
            return self.context.spark.createDataFrame(self._safe_for_spark_inference(data))
        except Exception:  # noqa: BLE001 — quality history is best-effort
            import pandas as pd  # type: ignore

            return pd.DataFrame(data)

    @staticmethod
    def _safe_for_spark_inference(records: list) -> list:
        """JSON-encode any field that is ``None``/``[]``/``{}`` in *every*
        record before handing rows to ``spark.createDataFrame``.

        Spark infers a column's type by sampling values across rows; a
        column that is an empty list/dict (or ``None``) in every sampled row
        has no element to infer a type from, and ``createDataFrame`` raises
        ``PySparkValueError [CANNOT_DETERMINE_TYPE]`` — even though the same
        field, non-empty in even one row, infers fine. This hit
        ``save_report`` in particular: ``QualityReport.persistence_warnings``
        is an empty list on every successful run, so every non-JSON report
        save failed here and was silently swallowed by its caller's
        ``except Exception: logger.warning(...)``, leaving `reports/`
        (`gate_results`, `baseline`, and `history` are unaffected — none of
        their fields are container-typed) empty with no error surfaced.

        Only genuinely ambiguous fields are touched — a field with real data
        in at least one record still gets Spark's normal inferred
        ArrayType/StructType column, unchanged from before this fix.
        """
        if not records:
            return records

        def _is_ambiguous(value: Any) -> bool:
            return value is None or (isinstance(value, (list, dict)) and not value)

        ambiguous_keys = {
            key for key in records[0] if all(_is_ambiguous(record.get(key)) for record in records)
        }
        if not ambiguous_keys:
            return records

        return [
            {
                key: (json.dumps(value, default=str) if key in ambiguous_keys else value)
                for key, value in record.items()
            }
            for record in records
        ]

    def _from_dataframe(self, df: Any):
        if hasattr(df, "toPandas"):
            return df.toPandas().to_dict(orient="records")
        return df.to_dict(orient="records")

    def _write_with_io(self, data_list: list, path: Path):
        from ducta.gate.factories import WriterFactory

        df = self._to_dataframe(data_list)
        writer = WriterFactory(self.context).get_handler(self.format)
        # Ducta's own files, rewritten whole: a new column (the history's `metrics`
        # and `failed_checks` after an upgrade) must not stop the rewrite, as the
        # schema guard for a pipeline's own tables would.
        write_config = {"mode": "overwrite", "format": self.format, "overwrite_schema": True}
        write_config.update(self.writer_options)
        writer.write(df, str(path), write_config)

    def _read_with_io(self, path: Path, strict: bool = False) -> Optional[list]:
        """The records at *path*, or ``None`` when there are none.

        With *strict*, only "no such file" answers ``None``; any other failure (a
        throttled bucket, a lost connection, a corrupt file) raises. Baseline and
        history read strictly: a ``None`` there means "start a new one", so a
        transient error must not replace the baseline with today's data or the
        history with a single row.
        """
        from ducta.gate.factories import ReaderFactory

        try:
            reader = ReaderFactory(self.context).get_handler(self.format)
            df = reader.read(str(path), {"format": self.format})
            return cast(Optional[List[Any]], self._from_dataframe(df))
        except Exception as e:
            if strict and not _is_not_found(e):
                raise
            logger.debug(f"Failed to read {self.format} from {path}: {e}")
            return None

    def save_report(self, report, run_id, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        if self.format == "json":
            _write_json_atomic(
                self._reports_dir(dataset_name, pipeline_name) / f"{_sanitize_run_id(run_id)}.json",
                report,
            )
        else:
            records = [report]
            for r in records:
                r["results"] = json.dumps(r.get("results", []), default=str)
            self._write_with_io(
                records,
                self._reports_dir(dataset_name, pipeline_name)
                / f"{_sanitize_run_id(run_id)}.{self.format}",
            )

    def load_report(self, run_id, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        if self.format == "json":
            return _read_json_safe(
                self._reports_dir(dataset_name, pipeline_name, create=False)
                / f"{_sanitize_run_id(run_id)}.json"
            )
        else:
            records = self._read_with_io(
                self._reports_dir(dataset_name, pipeline_name, create=False)
                / f"{_sanitize_run_id(run_id)}.{self.format}"
            )
            if records and len(records) > 0:
                report = records[0]
                if isinstance(report.get("results"), str):
                    report["results"] = json.loads(report["results"])
                # persistence_warnings is normally [] and so gets JSON-encoded
                # by _to_dataframe's _safe_for_spark_inference (Spark can't
                # infer a type from an empty list) — undo that here the same
                # way results is unpacked above, for any (unlikely) case a
                # single-element non-empty list also went through it.
                if isinstance(report.get("persistence_warnings"), str):
                    report["persistence_warnings"] = json.loads(report["persistence_warnings"])
                return report
            return None

    def save_baseline(self, baseline, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        if self.format == "json":
            _write_json_atomic(
                self._dataset_dir(dataset_name, pipeline_name) / "baseline.json", baseline
            )
        else:
            records = [
                {"column": k, "metrics": json.dumps(v, default=str)} for k, v in baseline.items()
            ]
            self._write_with_io(
                records, self._dataset_dir(dataset_name, pipeline_name) / f"baseline.{self.format}"
            )

    def load_baseline(self, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        if self.format == "json":
            return _read_json_tolerant(
                self._dataset_dir(dataset_name, pipeline_name, create=False) / "baseline.json"
            )
        else:
            records = self._read_with_io(
                self._dataset_dir(dataset_name, pipeline_name, create=False)
                / f"baseline.{self.format}",
                strict=True,
            )
            if records is not None:
                return {r["column"]: json.loads(r["metrics"]) for r in records}
            return None

    def save_history(self, history, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        if self.format == "json":
            _write_json_atomic(
                self._dataset_dir(dataset_name, pipeline_name) / "history.json", history
            )
        else:
            self._write_with_io(
                [_encode_history_entry(entry) for entry in history],
                self._dataset_dir(dataset_name, pipeline_name) / f"history.{self.format}",
            )

    def load_history(self, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        if self.format == "json":
            return _read_json_tolerant(
                self._dataset_dir(dataset_name, pipeline_name, create=False) / "history.json"
            )
        else:
            records = self._read_with_io(
                self._dataset_dir(dataset_name, pipeline_name, create=False)
                / f"history.{self.format}",
                strict=True,
            )
            return None if records is None else [_decode_history_entry(r) for r in records]

    def append_history(self, dataset_name, metric_entry, pipeline_name=DEFAULT_PIPELINE_NAME):
        if self.format == "json":
            _append_json_history(
                self._dataset_dir(dataset_name, pipeline_name) / "history.json", metric_entry
            )
        else:
            # Non-JSON formats have no cheap incremental append, so this does a
            # full load-modify-save; without a lock around that, two concurrent
            # appends can each read the same old history and the later save wins,
            # silently dropping the other's entry. Locks on a sentinel file since
            # the writer/reader abstractions don't expose a raw file handle to
            # flock directly (unlike the json branch above). A cloud location has
            # no local file to lock on: there the append is unserialised.
            history_file = self._dataset_dir(dataset_name, pipeline_name) / f"history.{self.format}"
            if self._is_cloud_path(str(self._root)):
                self._extend_history(history_file, metric_entry, dataset_name, pipeline_name)
                return
            with open(history_file.with_name("history.lock"), "a+") as lockf:
                with exclusive_lock(lockf):
                    self._extend_history(history_file, metric_entry, dataset_name, pipeline_name)

    def _extend_history(self, history_file, metric_entry, dataset_name, pipeline_name) -> None:
        """Load, extend and save the non-JSON history. Errors propagate.

        ``load_history`` reads strictly: a read error raises (and aborts the append)
        instead of answering ``None``, which would become ``[]`` and replace the whole
        history with a single row. A local file that exists but reads as nothing is
        refused the same way.
        """
        history = self.load_history(dataset_name, pipeline_name)
        if history is None:
            if not self._is_cloud_path(str(self._root)) and history_file.exists():
                raise RuntimeError(
                    f"{history_file} exists but could not be read; the history is left "
                    "untouched instead of being overwritten with one entry"
                )
            history = []
        history.append(metric_entry)
        self.save_history(history[-HISTORY_MAX_ENTRIES:], dataset_name, pipeline_name)

    def save_gate_result(
        self, gate_result, run_id, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME
    ):
        d = self._dataset_dir(dataset_name, pipeline_name) / "gate_results"
        if not self._is_cloud_path(str(self._root)):
            self._base_io._prepare_local_directory(str(d))
        if self.format == "json":
            _write_json_atomic(d / f"{_sanitize_run_id(run_id)}.json", gate_result)
        else:
            gate_result["triggered_rules"] = json.dumps(
                gate_result.get("triggered_rules", []), default=str
            )
            self._write_with_io([gate_result], d / f"{_sanitize_run_id(run_id)}.{self.format}")

    def load_gate_result(self, run_id, dataset_name, pipeline_name=DEFAULT_PIPELINE_NAME):
        if self.format == "json":
            return _read_json_safe(
                self._dataset_dir(dataset_name, pipeline_name, create=False)
                / "gate_results"
                / f"{_sanitize_run_id(run_id)}.json"
            )
        else:
            d = self._dataset_dir(dataset_name, pipeline_name, create=False) / "gate_results"
            records = self._read_with_io(d / f"{_sanitize_run_id(run_id)}.{self.format}")
            if records and len(records) > 0:
                result = records[0]
                if isinstance(result.get("triggered_rules"), str):
                    result["triggered_rules"] = json.loads(result["triggered_rules"])
                return result
            return None

    def list_reports(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> List[str]:
        """Return the run_ids with a persisted report for *dataset_name*."""
        if self._is_cloud_path(str(self._root)):
            logger.warning(
                "list_reports() is not supported for cloud storage paths ({}); "
                "returning empty list",
                self._root,
            )
            return []
        try:
            reports_dir = self._reports_dir(dataset_name, pipeline_name, create=False)
            return sorted(f.stem for f in reports_dir.glob(f"*.{self.format}"))
        except Exception as e:  # noqa: BLE001 — logged: quality history is best-effort
            logger.debug(f"Failed to list reports for '{dataset_name}': {e}")
            return []

    def list_reports_by_recency(
        self, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> List[str]:
        """Like list_reports(), but ordered most-recent-first by file mtime.

        Not supported for cloud storage paths — mtime isn't reliably
        meaningful there, same limitation as list_reports() itself — so
        this falls back to list_reports()'s own order in that case.
        """
        if self._is_cloud_path(str(self._root)):
            return self.list_reports(dataset_name, pipeline_name)
        try:
            reports_dir = self._reports_dir(dataset_name, pipeline_name, create=False)
            files = sorted(
                reports_dir.glob(f"*.{self.format}"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            return [f.stem for f in files]
        except Exception as e:  # noqa: BLE001 — logged: quality history is best-effort
            logger.debug(f"Failed to list reports by recency for '{dataset_name}': {e}")
            return []

    def delete_report(
        self, run_id: str, dataset_name: str, pipeline_name: str = DEFAULT_PIPELINE_NAME
    ) -> bool:
        """Delete a stored report. Returns False if it didn't exist."""
        if self._is_cloud_path(str(self._root)):
            logger.warning(
                "delete_report() is not supported for cloud storage paths ({})", self._root
            )
            return False
        path = (
            self._reports_dir(dataset_name, pipeline_name, create=False)
            / f"{_sanitize_run_id(run_id)}.{self.format}"
        )
        if not path.exists():
            return False
        if path.is_dir():
            # Spark writes parquet/csv/delta as a directory: unlink() refused it.
            import shutil

            shutil.rmtree(path)
        else:
            path.unlink()
        return True

    def _list_datasets_in(self, pipeline_dir: Path) -> List[str]:
        return sorted(
            p.name
            for p in pipeline_dir.iterdir()
            if p.is_dir()
            and (p / "reports").is_dir()
            and any((p / "reports").glob(f"*.{self.format}"))
        )

    def list_datasets(self, pipeline_name: Optional[str] = None) -> List[str]:
        """Return dataset names with at least one persisted report."""
        if self._is_cloud_path(str(self._root)):
            logger.warning(
                "list_datasets() is not supported for cloud storage paths ({}); "
                "returning empty list",
                self._root,
            )
            return []
        try:
            if pipeline_name is not None:
                pipeline_dir = self._root / _sanitize_dataset_name(pipeline_name)
                if not pipeline_dir.is_dir():
                    return []
                return self._list_datasets_in(pipeline_dir)

            qualified: List[str] = []
            for pipeline_dir in self._root.iterdir():
                if not pipeline_dir.is_dir():
                    continue
                for dataset_name in self._list_datasets_in(pipeline_dir):
                    qualified.append(f"{pipeline_dir.name}/{dataset_name}")
            return sorted(qualified)
        except Exception as e:  # noqa: BLE001 — logged: quality history is best-effort
            logger.debug(f"Failed to list datasets: {e}")
            return []
