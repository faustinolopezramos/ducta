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

from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, Set, Tuple

from ducta.gate.constants import SupportedFormats
from ducta.gate.exceptions import ConfigurationError, FormatNotSupportedError

#: The engines a dataset can be read and written with.
ENGINES = ("spark", "pandas")

#: Handlers registered for every factory: ``(kind, engine) -> {format: class}``.
_GLOBAL: Dict[Tuple[str, str], Dict[str, Any]] = {}


def _check_engine(engine: str) -> str:
    engine = str(engine or "spark").lower()
    if engine not in ENGINES:
        raise ConfigurationError(f"Unknown engine '{engine}': use {' or '.join(ENGINES)}")
    return engine


def register_reader(name: str, reader_cls: Any, engine: str = "spark") -> None:
    """Make *reader_cls* read format *name* with *engine*, in every pipeline of this process.

    The class is built with the run's context and needs ``read(source, config)``; it
    wins over Ducta's own reader of that format (a factory's ``register_reader`` wins
    over it in turn, for that factory alone).
    """
    _GLOBAL.setdefault(("reader", _check_engine(engine)), {})[name.lower()] = reader_cls


def register_writer(name: str, writer_cls: Any, engine: str = "spark") -> None:
    """Make *writer_cls* write format *name* with *engine* (``write(df, path, config)``)."""
    _GLOBAL.setdefault(("writer", _check_engine(engine)), {})[name.lower()] = writer_cls


def unregister(kind: str, name: str, engine: str = "spark") -> None:
    """Forget a handler :func:`register_reader`/:func:`register_writer` added."""
    _GLOBAL.get((kind, _check_engine(engine)), {}).pop(name.lower(), None)


def pandas_formats(kind: str) -> Set[str]:
    """The formats the pandas engine reads (``kind="reader"``) or writes (``"writer"``):
    its built-in ones and those registered with :func:`register_reader` /
    :func:`register_writer` so far."""
    from ducta.gate import pandas_io

    builtin = pandas_io.READERS if kind == "reader" else pandas_io.WRITERS
    return set(builtin) | set(_GLOBAL.get((kind, "pandas"), {}))


def engine_for(config: Dict[str, Any], context_manager: Any) -> str:
    """The engine of one dataset: its own ``engine``, else ``settings.engine``, else
    Spark. What a node returns does not choose it: a pandas frame on a Spark dataset is
    converted, as always."""
    engine = (config or {}).get("engine")
    if not engine:
        engine = context_manager.get_nested("global_config.engine", None)
    return _check_engine(engine or "spark")


class BaseFactory(ABC):
    """Base factory class with common registry management.

    Where a format's handler comes from, first match wins: this factory's own
    :meth:`register`, then :func:`register_reader`/:func:`register_writer`, then
    Ducta's built-in handlers of the factory's engine.
    """

    kind = ""

    def __init__(self, context: Any, engine: str = "spark"):
        self.context = context
        self.engine = _check_engine(engine)
        self._registry: Dict[
            str, Any
        ] = {}  # format -> handler *class* (built-in or registered here)
        self._overrides: Dict[str, Any] = {}  # format -> class registered on this factory
        self._instances: Dict[str, Any] = {}  # format -> handler *instance* (lazy)
        self._cache_context: Dict[str, Any] = {}  # format -> context used at cache time
        self._classes: Dict[str, Any] = {}  # format -> class the cached instance was made from
        self._register_handlers()

    @abstractmethod
    def _register_handlers(self) -> None:
        """Register available handler classes. Must be implemented by subclasses."""
        ...

    def _class_for(self, format_key: str) -> Optional[Any]:
        return (
            self._overrides.get(format_key)
            or _GLOBAL.get((self.kind, self.engine), {}).get(format_key)
            or self._registry.get(format_key)
        )

    def get_handler(self, format_name: str) -> Any:
        """Get (or lazily create) handler for the specified format."""
        format_key = format_name.lower()
        cls = self._class_for(format_key)
        if cls is None:
            where = "" if self.engine == "spark" else f" with engine '{self.engine}'"
            raise FormatNotSupportedError(f"Format '{format_name}' not supported{where}")
        if (
            format_key not in self._instances
            or self._cache_context.get(format_key) is not self.context
            or self._classes.get(format_key) is not cls
        ):
            self._instances[format_key] = cls(self.context)
            self._cache_context[format_key] = self.context
            self._classes[format_key] = cls
        return self._instances[format_key]

    def supports(self, format_name: str) -> bool:
        """Whether a handler is registered for ``format_name``."""
        return self._class_for(str(format_name).lower()) is not None

    def register(self, name: str, handler_cls: Any) -> None:
        """Register (or override) a handler class for `name` on this factory instance."""
        key = name.lower()
        self._registry[key] = handler_cls
        self._overrides[key] = handler_cls
        self._instances.pop(key, None)
        self._cache_context.pop(key, None)


class ReaderFactory(BaseFactory):
    """Factory for creating data readers."""

    kind = "reader"

    def _register_handlers(self) -> None:
        """Register available readers."""
        if self.engine == "pandas":
            from .pandas_io import READERS

            self._registry = dict(READERS)
            return
        from .readers import (
            AvroReader,
            CSVReader,
            DeltaReader,
            JSONReader,
            ORCReader,
            ParquetReader,
            PickleReader,
            QueryReader,
            XMLReader,
        )

        self._registry = {
            SupportedFormats.PARQUET.value: ParquetReader,
            SupportedFormats.JSON.value: JSONReader,
            SupportedFormats.CSV.value: CSVReader,
            SupportedFormats.DELTA.value: DeltaReader,
            SupportedFormats.PICKLE.value: PickleReader,
            SupportedFormats.AVRO.value: AvroReader,
            SupportedFormats.ORC.value: ORCReader,
            SupportedFormats.XML.value: XMLReader,
            SupportedFormats.QUERY.value: QueryReader,
        }

    def get_reader(self, format_name: str) -> Any:
        """Get reader for specified format."""
        return self.get_handler(format_name)

    def register_reader(self, name: str, reader_cls: Any) -> None:
        """Register (or override) a reader class for `name` on this instance."""
        self.register(name, reader_cls)


class WriterFactory(BaseFactory):
    """Factory for creating data writers."""

    kind = "writer"

    def _register_handlers(self) -> None:
        """Register available writers."""
        if self.engine == "pandas":
            from .pandas_io import WRITERS

            self._registry = dict(WRITERS)
            return
        from .writers import CSVWriter, DeltaWriter, JSONWriter, ORCWriter, ParquetWriter

        self._registry = {
            SupportedFormats.DELTA.value: DeltaWriter,
            SupportedFormats.PARQUET.value: ParquetWriter,
            SupportedFormats.CSV.value: CSVWriter,
            SupportedFormats.JSON.value: JSONWriter,
            SupportedFormats.ORC.value: ORCWriter,
        }

    def get_writer(self, format_name: str) -> Any:
        """Get writer for specified format."""
        return self.get_handler(format_name)

    def register_writer(self, name: str, writer_cls: Any) -> None:
        """Register (or override) a writer class for `name` on this instance."""
        self.register(name, writer_cls)
