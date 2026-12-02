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

The pandas engine: CSV, JSON (lines), Parquet and Excel read into, and written from,
pandas DataFrames — a pipeline that never starts Spark (``engine: pandas`` on a dataset,
or ``settings.engine: pandas`` for the project). Parquet needs ``pyarrow``
(``pip install "ducta[local]"``); Excel needs ``python-calamine`` (``ducta[excel]``).

Paths follow Spark's layout so either engine reads what the other wrote: a dataset is a
folder of ``part-*`` files (a single file is read too).
"""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List

from loguru import logger  # type: ignore

from ducta.gate.base import BaseIO
from ducta.gate.exceptions import ReadOperationError, WriteOperationError

#: format -> file suffix of the part files the writers produce.
_SUFFIX = {"csv": ".csv", "json": ".json", "parquet": ".parquet"}


def _files(source: str, suffixes: tuple) -> List[Path]:
    path = Path(source)
    if path.is_file():
        return [path]
    if not path.is_dir():
        raise ReadOperationError(f"Nothing to read at {source}")
    files = sorted(
        f
        for f in path.rglob("*")
        if f.is_file() and f.suffix.lower() in suffixes and not f.name.startswith(("_", "."))
    )
    if not files:
        raise ReadOperationError(f"No {'/'.join(suffixes)} files under {source}")
    return files


def _options(config: Dict[str, Any]) -> Dict[str, Any]:
    return dict(config.get("options") or {})


class PandasReaderBase(BaseIO):
    """Read every part file of a dataset and stack them."""

    suffixes: tuple = ()

    def read_one(self, path: Path, options: Dict[str, Any]) -> Any:  # pragma: no cover - abstract
        raise NotImplementedError

    def read(self, source: str, config: Dict[str, Any]) -> Any:
        import pandas as pd

        options = _options(config)
        try:
            frames = [self.read_one(f, options) for f in _files(source, self.suffixes)]
        except ReadOperationError:
            raise
        except Exception as e:  # noqa: BLE001 — the library's own message says what is wrong
            raise ReadOperationError(f"pandas could not read {source}: {e}") from e
        frame = frames[0] if len(frames) == 1 else pd.concat(frames, ignore_index=True)
        logger.info("Read {} rows from {} (pandas)", len(frame), source)
        return frame


class PandasCSVReader(PandasReaderBase):
    """Spark's CSV options, as pandas spells them: ``header``, ``sep``/``delimiter``,
    ``encoding``, plus ``decimal``."""

    suffixes = (".csv", ".tsv", ".txt")

    def read_one(self, path: Path, options: Dict[str, Any]) -> Any:
        import pandas as pd

        header = str(options.get("header", "true")).lower() not in ("false", "0", "no")
        return pd.read_csv(
            path,
            sep=options.get("sep", options.get("delimiter", ",")),
            header=0 if header else None,
            encoding=options.get("encoding", "utf-8"),
            decimal=options.get("decimal", "."),
        )


class PandasJSONReader(PandasReaderBase):
    """JSON lines, as Spark writes them (``multiLine: true`` for one document)."""

    suffixes = (".json", ".jsonl")

    def read_one(self, path: Path, options: Dict[str, Any]) -> Any:
        import pandas as pd

        multi = str(options.get("multiLine", "false")).lower() in ("true", "1", "yes")
        return pd.read_json(path, lines=not multi)


class PandasParquetReader(PandasReaderBase):
    suffixes = (".parquet",)

    def read_one(self, path: Path, options: Dict[str, Any]) -> Any:
        import pandas as pd

        return pd.read_parquet(path)


class PandasExcelReader(PandasReaderBase):
    """``options: {sheet: <name>}``; formulas are read as the values the file saved."""

    suffixes = (".xlsx", ".xls")

    def read_one(self, path: Path, options: Dict[str, Any]) -> Any:
        import pandas as pd

        try:
            import python_calamine  # type: ignore  # noqa: F401
        except ImportError as e:
            raise ReadOperationError(
                'Excel needs python-calamine: pip install "ducta[excel]"'
            ) from e
        return pd.read_excel(path, sheet_name=options.get("sheet", 0), engine="calamine")


class PandasWriterBase(BaseIO):
    """Write a pandas DataFrame as one part file in the dataset's folder.

    ``write_mode``: ``overwrite`` (default) replaces the folder in one step, ``append``
    adds a part, ``ignore`` leaves existing data, ``error`` refuses it. ``merge`` is
    Delta's, on Spark.
    """

    format_name = ""

    def write_one(
        self, frame: Any, target: Path, options: Dict[str, Any]
    ) -> None:  # pragma: no cover
        raise NotImplementedError

    def write(self, dataframe: Any, path: str, config: Dict[str, Any]) -> None:
        import pandas as pd

        if hasattr(dataframe, "toPandas"):  # a node whose other outputs are Spark's
            dataframe = dataframe.toPandas()
        if not isinstance(dataframe, pd.DataFrame):
            raise WriteOperationError(
                f"The pandas engine writes pandas DataFrames, got {type(dataframe).__name__}"
            )
        mode = str(config.get("write_mode") or "overwrite").lower()
        if mode not in ("overwrite", "append", "ignore", "error", "errorifexists"):
            raise WriteOperationError(f"write_mode '{mode}' needs Spark (engine: spark)")
        folder = Path(path)
        exists = folder.exists() and any(folder.iterdir()) if folder.is_dir() else folder.exists()
        if exists and mode == "ignore":
            logger.info("{} exists: left as it is (write_mode: ignore)", path)
            return
        if exists and mode in ("error", "errorifexists"):
            raise WriteOperationError(f"{path} exists (write_mode: error)")
        part = f"part-{uuid.uuid4().hex[:12]}{_SUFFIX[self.format_name]}"
        options = _options(config)
        try:
            if mode == "append" and exists:
                folder.mkdir(parents=True, exist_ok=True)
                self.write_one(dataframe, folder / part, options)
            else:
                staging = folder.with_name(f".{folder.name}.{uuid.uuid4().hex[:8]}")
                staging.mkdir(parents=True)
                try:
                    self.write_one(dataframe, staging / part, options)
                    (staging / "_SUCCESS").touch()
                    old = folder.with_name(f".{folder.name}.old.{uuid.uuid4().hex[:8]}")
                    if folder.exists():
                        os.replace(folder, old)
                    os.replace(staging, folder)
                    shutil.rmtree(old, ignore_errors=True)
                finally:
                    shutil.rmtree(staging, ignore_errors=True)
        except WriteOperationError:
            raise
        except Exception as e:  # noqa: BLE001 — the library's own message says what is wrong
            raise WriteOperationError(f"pandas could not write {path}: {e}") from e
        logger.info("Wrote {} rows to {} (pandas, {})", len(dataframe), path, mode)


class PandasParquetWriter(PandasWriterBase):
    format_name = "parquet"

    def write_one(self, frame: Any, target: Path, options: Dict[str, Any]) -> None:
        frame.to_parquet(target, index=False)


class PandasCSVWriter(PandasWriterBase):
    format_name = "csv"

    def write_one(self, frame: Any, target: Path, options: Dict[str, Any]) -> None:
        header = str(options.get("header", "true")).lower() not in ("false", "0", "no")
        frame.to_csv(
            target,
            index=False,
            header=header,
            sep=options.get("sep", options.get("delimiter", ",")),
        )


class PandasJSONWriter(PandasWriterBase):
    format_name = "json"

    def write_one(self, frame: Any, target: Path, options: Dict[str, Any]) -> None:
        frame.to_json(target, orient="records", lines=True, date_format="iso")


READERS = {"csv": PandasCSVReader, "json": PandasJSONReader, "parquet": PandasParquetReader,
           "excel": PandasExcelReader}  # fmt: skip
WRITERS = {"parquet": PandasParquetWriter, "csv": PandasCSVWriter, "json": PandasJSONWriter}
