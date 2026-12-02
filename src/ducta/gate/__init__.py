# Lazy (PEP 562): importing a submodule such as ``ducta.gate.pandas_io`` or ``ducta.gate.sql``
# must not load the Spark readers and writers below. Names resolve on first use.
from typing import Any

_LAZY = {
    "BaseIO": "ducta.gate.base",
    "CLOUD_URI_PREFIXES": "ducta.gate.constants",
    "DEFAULT_CSV_OPTIONS": "ducta.gate.constants",
    "DEFAULT_ENCODING": "ducta.gate.constants",
    "DEFAULT_VACUUM_RETENTION_HOURS": "ducta.gate.constants",
    "MIN_VACUUM_RETENTION_HOURS": "ducta.gate.constants",
    "ExecutionMode": "ducta.gate.constants",
    "SupportedFormats": "ducta.gate.constants",
    "WriteMode": "ducta.gate.constants",
    "is_cloud_path": "ducta.gate.constants",
    "ContextManager": "ducta.gate.context_manager",
    "ConfigurationError": "ducta.gate.exceptions",
    "DataValidationError": "ducta.gate.exceptions",
    "FormatNotSupportedError": "ducta.gate.exceptions",
    "IOManagerError": "ducta.gate.exceptions",
    "MissingDependencyError": "ducta.gate.exceptions",
    "ReadOperationError": "ducta.gate.exceptions",
    "WriteOperationError": "ducta.gate.exceptions",
    "ENGINES": "ducta.gate.factories",
    "BaseFactory": "ducta.gate.factories",
    "ReaderFactory": "ducta.gate.factories",
    "WriterFactory": "ducta.gate.factories",
    "register_reader": "ducta.gate.factories",
    "register_writer": "ducta.gate.factories",
    "clear": "ducta.gate.handoff",
    "get_store": "ducta.gate.handoff",
    "is_enabled": "ducta.gate.handoff",
    "normalize_key": "ducta.gate.handoff",
    "offer": "ducta.gate.handoff",
    "take": "ducta.gate.handoff",
    "InputLoader": "ducta.gate.input",
    "DataOutputManager": "ducta.gate.output",
    "UnityCatalogConfig": "ducta.gate.output",
    "UnityCatalogManager": "ducta.gate.output",
    "join_cloud_path": "ducta.gate.output",
    "parse_iso_datetime": "ducta.gate.output",
    "validate_date_range": "ducta.gate.output",
    "AvroReader": "ducta.gate.readers",
    "CSVReader": "ducta.gate.readers",
    "DeltaReader": "ducta.gate.readers",
    "JSONReader": "ducta.gate.readers",
    "ORCReader": "ducta.gate.readers",
    "ParquetReader": "ducta.gate.readers",
    "PickleReader": "ducta.gate.readers",
    "QueryReader": "ducta.gate.readers",
    "SparkReaderBase": "ducta.gate.readers",
    "XMLReader": "ducta.gate.readers",
    "SQLGLOT_AVAILABLE": "ducta.gate.sql",
    "SQLSanitizer": "ducta.gate.sql",
    "ConfigValidator": "ducta.gate.validators",
    "DataValidator": "ducta.gate.validators",
    "BaseSparkWriter": "ducta.gate.writers",
    "CSVWriter": "ducta.gate.writers",
    "DeltaWriter": "ducta.gate.writers",
    "JSONWriter": "ducta.gate.writers",
    "ORCWriter": "ducta.gate.writers",
    "ParquetWriter": "ducta.gate.writers",
    "normalize_partition_config": "ducta.gate.writers",
}


def __getattr__(name: str) -> Any:
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module 'ducta.gate' has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list:
    return sorted(set(globals()) | set(_LAZY))


__all__ = [
    # base
    "BaseIO",
    # constants
    "CLOUD_URI_PREFIXES",
    "DEFAULT_CSV_OPTIONS",
    "DEFAULT_ENCODING",
    "DEFAULT_VACUUM_RETENTION_HOURS",
    "ExecutionMode",
    "is_cloud_path",
    "MIN_VACUUM_RETENTION_HOURS",
    "SupportedFormats",
    "WriteMode",
    # context_manager
    "ContextManager",
    # exceptions
    "ConfigurationError",
    "DataValidationError",
    "FormatNotSupportedError",
    "IOManagerError",
    "MissingDependencyError",
    "ReadOperationError",
    "WriteOperationError",
    # factories
    "BaseFactory",
    "ReaderFactory",
    "WriterFactory",
    "ENGINES",
    "register_reader",
    "register_writer",
    # handoff
    "clear",
    "get_store",
    "is_enabled",
    "normalize_key",
    "offer",
    "take",
    # input
    "InputLoader",
    # output
    "DataOutputManager",
    "join_cloud_path",
    "parse_iso_datetime",
    "UnityCatalogConfig",
    "UnityCatalogManager",
    "validate_date_range",
    # readers
    "AvroReader",
    "CSVReader",
    "DeltaReader",
    "JSONReader",
    "ORCReader",
    "ParquetReader",
    "PickleReader",
    "QueryReader",
    "SparkReaderBase",
    "XMLReader",
    # sql
    "SQLGLOT_AVAILABLE",
    "SQLSanitizer",
    # validators
    "ConfigValidator",
    "DataValidator",
    # writers
    "BaseSparkWriter",
    "CSVWriter",
    "DeltaWriter",
    "JSONWriter",
    "normalize_partition_config",
    "ORCWriter",
    "ParquetWriter",
]
