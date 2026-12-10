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

from typing import Any, Dict, List

from loguru import logger  # type: ignore

from ducta.gate.base import BaseIO
from ducta.gate.constants import CSV_WRITE_DEFAULTS, WriteMode
from ducta.gate.exceptions import ConfigurationError, WriteOperationError
from ducta.gate.sql import checked_predicate, replace_where_clause, validate_predicate
from ducta.gate.validators import ConfigValidator, DataValidator

DESTINATION_EMPTY_ERROR = "Destination path cannot be empty"

_data_validator = DataValidator()


def normalize_partition_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize partition configuration keys."""
    partition_val = config.get("partition")
    if partition_val is None:
        partition_val = config.get("partition_col")
    if partition_val is None:
        partition_val = config.get("partition_columns")

    if partition_val is not None:
        config = {**config}  # shallow copy – do not mutate caller's dict
        config["partition"] = partition_val
        config["partition_col"] = (
            partition_val[0]
            if isinstance(partition_val, (list, tuple)) and len(partition_val) == 1
            else partition_val
        )
        config["partition_columns"] = (
            partition_val if isinstance(partition_val, list) else [partition_val]
        )
    return config


def vetted_write_options(options: Any) -> Dict[str, Any]:
    """A writer's ``options`` with any ``replaceWhere`` checked to be a plain predicate.

    Spark parses that option as SQL, and it reaches the writer after the predicate Ducta
    built or validated, so it would replace it.
    """
    if not options:
        return {}
    if not isinstance(options, dict):
        raise ConfigurationError(f"Writer options must be a mapping, got {type(options).__name__}")
    vetted = dict(options)
    for key, value in vetted.items():
        if str(key).lower() == "replacewhere":
            vetted[key] = checked_predicate(value, f"options.{key}")
    return vetted


class BaseSparkWriter(BaseIO):
    """Base class for all Spark writers: a shared write template plus write-mode,
    partition, ``overwriteSchema`` and ``replaceWhere`` handling."""

    FORMAT: str = ""  # Override in concrete writer subclasses
    MAX_RECOMMENDED_PARTITIONS: int = 5

    def _prepare_write_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """Hook for subclasses to customize config before writing."""
        return config

    def write(self, dataframe: Any, destination: str, config: Dict[str, Any]) -> None:
        """Write data to destination using Spark."""
        if not destination or not str(destination).strip():
            raise ConfigurationError(DESTINATION_EMPTY_ERROR)

        config = self._prepare_write_config(config)

        self._print_write_separator(destination)
        logger.info("Writing {} data to: {}", self.FORMAT.upper(), destination)

        try:
            writer = self._configure_spark_writer(dataframe, config)
            writer.save(destination)
            logger.success("{} data written successfully to: {}", self.FORMAT.upper(), destination)
        except WriteOperationError:
            raise
        except Exception as error:
            raise WriteOperationError(
                f"Failed to write {self.FORMAT.upper()} to {destination}: {error}"
            ) from error

    def _configure_spark_writer(self, dataframe: Any, config: Dict[str, Any]) -> Any:
        """Configure Spark DataFrame writer with write mode and schema options."""
        config = normalize_partition_config(config)

        write_mode = self._determine_write_mode(config)
        _data_validator.validate_dataframe(
            dataframe, allow_empty=write_mode == WriteMode.OVERWRITE.value
        )
        writer = dataframe.write.format(self.FORMAT).mode(write_mode)
        logger.debug("Writer configured with mode: {}", write_mode)

        writer = self._apply_partition(writer, dataframe, config)
        writer = self._apply_overwrite_and_replacewhere(writer, config, write_mode)
        writer = self._apply_partition_overwrite(writer, config, write_mode)

        for option_key, option_value in vetted_write_options(config.get("options", {})).items():
            writer = writer.option(option_key, option_value)
            # The name only: a writer option can carry a key or a token, and DEBUG goes to
            # logs/ducta.log.
            logger.debug("Extra option applied: {}", option_key)

        return writer

    def _determine_write_mode(self, config: Dict[str, Any]) -> str:
        """Determine the write mode."""
        write_mode = config.get("write_mode", WriteMode.OVERWRITE.value)
        # A project's ``write.mode`` arrives as the settings enum, whose ``str()`` is
        # "WriteMode.OVERWRITE", not what Spark's ``.mode()`` accepts.
        write_mode = getattr(write_mode, "value", write_mode)
        valid_modes = [mode.value for mode in WriteMode]
        if write_mode not in valid_modes:
            raise ConfigurationError(f"Invalid write_mode '{write_mode}'. Valid: {valid_modes}")
        if write_mode == WriteMode.MERGE.value:
            # Reaching here means a non-Delta writer: DeltaWriter handles merge
            # itself and never configures a plain DataFrameWriter for it.
            raise ConfigurationError(
                f"write_mode 'merge' is supported only for format 'delta', not " f"'{self.FORMAT}'"
            )
        return str(write_mode)

    def _apply_partition(
        self,
        writer: Any,
        dataframe: Any,
        config: Dict[str, Any],
    ) -> Any:
        """Apply partitioning if configured and columns exist."""
        partition_columns = config.get("partition")
        if not partition_columns:
            return writer

        if isinstance(partition_columns, str):
            partition_columns = [partition_columns]
        elif not isinstance(partition_columns, list):
            raise ConfigurationError(
                f"Partition columns must be str or list, not {type(partition_columns)}"
            )

        if len(partition_columns) > self.MAX_RECOMMENDED_PARTITIONS:
            logger.warning(
                "Partitioning by {} columns may cause excessive small files. "
                "Consider reducing to {} or fewer columns for better performance. "
                "Current partitions: {}",
                len(partition_columns),
                self.MAX_RECOMMENDED_PARTITIONS,
                partition_columns,
            )

        _data_validator.validate_columns_exist(dataframe, partition_columns)
        writer = writer.partitionBy(*partition_columns)
        logger.debug("partitionBy applied: {}", partition_columns)
        return writer

    def _apply_overwrite_and_replacewhere(
        self, writer: Any, config: Dict[str, Any], write_mode: str
    ) -> Any:
        """Apply overwriteSchema and replaceWhere when appropriate.

        ``overwrite_schema`` is off unless the dataset asks for it: replacing a Delta
        table's schema is a decision, not a side effect of an overwrite (see
        :func:`refuse_schema_change`).
        """
        overwrite_schema = bool(config.get("overwrite_schema", False))
        if overwrite_schema and self.FORMAT in ("delta", "parquet"):
            writer = writer.option("overwriteSchema", "true")
            logger.debug("overwriteSchema=true applied")

        if (
            str(config.get("overwrite_strategy", "")).lower() == "replacewhere"
            and write_mode == WriteMode.OVERWRITE.value
        ):
            writer = self._apply_replace_where_strategy(writer, config)

        return writer

    def _apply_partition_overwrite(
        self, writer: Any, config: Dict[str, Any], write_mode: str
    ) -> Any:
        """``partition_overwrite: dynamic`` — an overwrite replaces only the partitions it wrote.

        Spark's default (static) deletes the whole dataset first, so a run for one day of a
        table partitioned by day left that day and nothing else. ``static`` is still the
        default: replacing everything is a valid choice and Ducta does not make the other one.
        A partition the run wrote no row for is not touched: it keeps what it had.
        """
        choice = str(config.get("partition_overwrite") or "static").lower()
        if choice == "static":
            return writer
        if choice != "dynamic":
            raise ConfigurationError(
                f"Invalid partition_overwrite '{choice}'. Valid: static, dynamic"
            )
        if self.FORMAT == "delta":
            raise ConfigurationError(
                "partition_overwrite 'dynamic' is for file formats; replace a slice of a "
                "Delta table with overwrite_strategy: replaceWhere or write mode merge"
            )
        if write_mode != WriteMode.OVERWRITE.value:
            raise ConfigurationError(
                f"partition_overwrite 'dynamic' needs write mode 'overwrite' (got '{write_mode}')"
            )
        if not config.get("partition"):
            raise ConfigurationError("partition_overwrite 'dynamic' needs partition columns")
        logger.debug("partitionOverwriteMode=dynamic applied")
        return writer.option("partitionOverwriteMode", "dynamic")

    def _apply_replace_where_strategy(self, writer: Any, config: Dict[str, Any]) -> Any:
        """Apply replaceWhere or replace_predicate for Delta format."""
        if self.FORMAT != "delta":
            raise ConfigurationError("overwrite_strategy=replaceWhere is supported only for Delta")

        predicate = config.get("replace_predicate")
        if predicate:
            predicate = checked_predicate(predicate, "replace_predicate")
            writer = writer.option("replaceWhere", predicate).option("overwriteSchema", "false")
            logger.debug("replaceWhere applied with custom predicate: {}", predicate)
            return writer

        partition_col = config.get("partition_col")
        start_date = config.get("start_date")
        end_date = config.get("end_date")
        missing = [
            key
            for key, value in {
                "partition_col": partition_col,
                "start_date": start_date,
                "end_date": end_date,
            }.items()
            if not value
        ]
        if missing:
            raise ConfigurationError(f"replaceWhere requires: {', '.join(missing)}")

        if not (
            ConfigValidator.validate_date_format(str(start_date))
            and ConfigValidator.validate_date_format(str(end_date))
        ):
            raise ConfigurationError(
                f"Invalid date format: {start_date} - {end_date}. Expected: YYYY-MM-DD"
            )

        predicate = replace_where_clause(str(partition_col), str(start_date), str(end_date))
        writer = writer.option("replaceWhere", predicate).option("overwriteSchema", "false")
        logger.debug("replaceWhere applied: {}", predicate)
        return writer

    def _print_write_separator(self, destination: str) -> None:
        """Tell the progress reporter (or the log) where the output is being saved."""
        if not self._report_progress("report_saving", destination):
            logger.debug("Saving output to: {}", destination)


class DeltaWriter(BaseSparkWriter):
    """Delta Lake writer with advanced partition, selective replace and MERGE support."""

    FORMAT = "delta"

    def write(self, dataframe: Any, destination: str, config: Dict[str, Any]) -> None:
        if config.get("write_mode") != WriteMode.MERGE.value:
            if self._determine_write_mode(config) == WriteMode.OVERWRITE.value:
                refuse_schema_change(
                    getattr(dataframe, "sparkSession", None) or self._ctx_spark(),
                    dataframe,
                    destination,
                    config,
                )
            super().write(dataframe, destination, config)
            return
        if not destination or not str(destination).strip():
            raise ConfigurationError(DESTINATION_EMPTY_ERROR)
        self._print_write_separator(destination)
        try:
            DeltaMerge(dataframe, destination, config).run(
                create=lambda rows: super(DeltaWriter, self).write(
                    rows, destination, {**config, "write_mode": WriteMode.OVERWRITE.value}
                )
            )
        except (WriteOperationError, ConfigurationError):
            raise
        except Exception as error:
            raise WriteOperationError(f"MERGE into {destination} failed: {error}") from error


class DeltaMerge:
    """Upsert a DataFrame into a Delta table by key.

    ``output.yaml``::

        write_mode: merge
        merge:
          keys: [order_id]                 # required
          when_matched: update_all         # update_all | {update: [cols]} | ignore
          when_not_matched: insert_all     # insert_all | ignore
          delete_when: "s._deleted = true" # optional; s = incoming batch, t = target
          schema_evolution: false
          dedupe_order_by: updated_at      # optional: keep the latest row per key

    Keys match null-safely (``<=>``): with plain ``=`` a row whose key is NULL
    never matches, so every re-run inserts it again and the write stops being
    idempotent. Duplicate keys in the incoming batch are rejected up front with
    the offending keys, rather than surfacing as Delta's "multiple source rows
    matched" halfway through the merge — unless ``dedupe_order_by`` names the
    column whose highest value wins (a stream's micro-batch often holds several
    changes of one key).
    """

    def __init__(self, dataframe: Any, destination: str, config: Dict[str, Any]) -> None:
        self.df = dataframe
        self.destination = destination
        self.spec = config.get("merge") or {}
        self.keys = self.spec.get("keys") or []
        if isinstance(self.keys, str):
            self.keys = [self.keys]
        validate_merge_spec(self.spec)

    def run(self, create: Any) -> None:
        """Merge into the target; ``create(rows)`` writes *rows* when there is none yet."""
        spark = self.df.sparkSession
        self._check_keys_exist()
        order_by = self.spec.get("dedupe_order_by")
        if order_by:
            self.df = latest_per_key(self.df, self.keys, str(order_by))
        self._check_no_duplicate_keys()

        target = self._target(spark)
        if target is None:
            logger.info("MERGE target {} does not exist yet — creating it", self.destination)
            create(self.df)  # deduplicated already: the first write keeps one row per key
            return

        builder = target.alias("t").merge(
            self.df.alias("s"),
            " AND ".join(f"t.{_quote(k)} <=> s.{_quote(k)}" for k in self.keys),
        )
        delete_when = self.spec.get("delete_when")
        if delete_when:
            builder = builder.whenMatchedDelete(condition=delete_when)

        when_matched = self.spec.get("when_matched", "update_all")
        if when_matched == "update_all":
            builder = builder.whenMatchedUpdateAll()
        elif isinstance(when_matched, dict):
            builder = builder.whenMatchedUpdate(
                set={_quote(c): f"s.{_quote(c)}" for c in when_matched["update"]}
            )

        if self.spec.get("when_not_matched", "insert_all") == "insert_all":
            # A row flagged for deletion that is not in the target must not be
            # inserted just because it did not match.
            builder = builder.whenNotMatchedInsertAll(
                condition=f"NOT ({delete_when})" if delete_when else None
            )

        conf_key = "spark.databricks.delta.schema.autoMerge.enabled"
        evolve = bool(self.spec.get("schema_evolution", False))
        previous = spark.conf.get(conf_key, None) if evolve else None
        if evolve:
            spark.conf.set(conf_key, "true")
        try:
            builder.execute()
        finally:
            if evolve:
                if previous is None:
                    spark.conf.unset(conf_key)
                else:
                    spark.conf.set(conf_key, previous)
        logger.success("MERGE into {} on {} completed", self.destination, self.keys)

    def _target(self, spark: Any) -> Any:
        try:
            from delta.tables import DeltaTable  # type: ignore
        except ModuleNotFoundError as e:
            raise ConfigurationError(
                "write_mode 'merge' needs the delta-spark package (pip install 'ducta[delta]')"
            ) from e
        except ImportError as e:
            raise ConfigurationError(
                f"write_mode 'merge' needs Delta, and delta-spark is installed but does not "
                f"import ({e}); `ducta check` names the cause"
            ) from e
        if "/" in self.destination or ":" in self.destination:
            if not DeltaTable.isDeltaTable(spark, self.destination):
                return None
            return DeltaTable.forPath(spark, self.destination)
        if not spark.catalog.tableExists(self.destination):
            return None
        return DeltaTable.forName(spark, self.destination)

    def _check_keys_exist(self) -> None:
        missing = [k for k in self.keys if k not in self.df.columns]
        order_by = self.spec.get("dedupe_order_by")
        if order_by and order_by not in self.df.columns:
            missing.append(order_by)
        when_matched = self.spec.get("when_matched", "update_all")
        if isinstance(when_matched, dict):
            missing += [c for c in when_matched["update"] if c not in self.df.columns]
        if missing:
            raise ConfigurationError(
                f"MERGE into {self.destination}: column(s) {missing} are not in the "
                f"output (columns: {self.df.columns})"
            )

    def _check_no_duplicate_keys(self) -> None:
        from pyspark.sql import functions as F  # type: ignore

        # An alias no column is called: a merge key named ``count`` would clash with the default.
        times = "__ducta_key_count"
        dupes = (
            self.df.groupBy(*self.keys).agg(F.count(F.lit(1)).alias(times)).where(F.col(times) > 1)
        )
        examples = dupes.limit(5).collect()
        if examples:
            total = dupes.count()
            shown = "; ".join(
                ", ".join(f"{k}={row[k]!r}" for k in self.keys) + f" (x{row[times]})"
                for row in examples
            )
            raise WriteOperationError(
                f"MERGE into {self.destination}: {total} key(s) appear more than once in "
                f"the incoming batch, so the merge is ambiguous — e.g. {shown}. "
                "Deduplicate the node's output by its merge keys, or set "
                "merge.dedupe_order_by: <column> to keep the latest row per key."
            )


def _existing_delta_schema(spark: Any, target: str) -> Any:
    """The schema of the Delta table at *target* (a path or a table name), or None.

    None when there is no table there yet, or it cannot be read: the write then
    goes ahead and Delta's own checks apply.
    """
    if spark is None or not target:
        return None
    try:
        if "/" in target or ":" in target or "\\" in target:
            from delta.tables import DeltaTable  # type: ignore

            if not DeltaTable.isDeltaTable(spark, target):
                return None
            return spark.read.format("delta").load(target).schema
        if not spark.catalog.tableExists(target):
            return None
        return spark.table(target).schema
    except Exception as error:  # noqa: BLE001
        logger.debug("Could not read the schema of {}: {}", target, error)
        return None


def _columns(schema: Any) -> Dict[str, str]:
    # Delta matches columns by name, case-insensitively, and ignores nullability.
    return {field.name.lower(): field.dataType.simpleString() for field in schema.fields}


def refuse_schema_change(spark: Any, dataframe: Any, target: str, config: Dict[str, Any]) -> None:
    """Refuse an overwrite that would change an existing Delta table's columns.

    Without ``overwriteSchema`` Delta rejects a new column or a changed type, but
    accepts an output that lacks a column: the table keeps it, filled with nulls,
    and the run succeeds. With ``overwriteSchema`` every change goes through
    silently. Both hide a schema change from whoever reads the table, so a change
    is an error unless the dataset says ``write.overwrite_schema: true``.
    """
    if bool(config.get("overwrite_schema", False)):
        return
    existing = _existing_delta_schema(spark, target)
    if existing is None:
        return
    from ducta.gate.fingerprinting import diff_schema_columns

    change = diff_schema_columns(_columns(existing), _columns(dataframe.schema))
    if change is None:
        return
    raise WriteOperationError(
        f"The output's columns differ from the Delta table at {target} ({change}); "
        "nothing was written. An overwrite keeps the table's schema: a missing column "
        "would be left as nulls, and a new column or a changed type is rejected. If the "
        "new schema is intended, set `write: {overwrite_schema: true}` on the dataset; "
        "otherwise fix the node so it produces the table's columns."
    )


def _quote(column: str) -> str:
    """A column name as a SQL identifier (a backtick in it is doubled)."""
    return "`" + str(column).replace("`", "``") + "`"


def latest_per_key(df: Any, keys: List[str], order_by: str) -> Any:
    """One row per merge key: the one with the highest *order_by* (nulls last)."""
    from pyspark.sql import Window  # type: ignore
    from pyspark.sql import functions as F  # type: ignore

    window = Window.partitionBy(*keys).orderBy(F.col(order_by).desc_nulls_last())
    return (
        df.withColumn("_ducta_rank", F.row_number().over(window))
        .where(F.col("_ducta_rank") == 1)
        .drop("_ducta_rank")
    )


def validate_merge_spec(spec: Any) -> None:
    """Raise ConfigurationError for a malformed ``merge:`` block (used by preflight too)."""
    if not isinstance(spec, dict) or not spec.get("keys"):
        raise ConfigurationError("write_mode 'merge' needs merge.keys: [<column>, ...]")
    when_matched = spec.get("when_matched", "update_all")
    if not (
        when_matched in ("update_all", "ignore")
        or (isinstance(when_matched, dict) and isinstance(when_matched.get("update"), list))
    ):
        raise ConfigurationError(
            "merge.when_matched must be 'update_all', 'ignore' or {update: [columns]}"
        )
    if spec.get("when_not_matched", "insert_all") not in ("insert_all", "ignore"):
        raise ConfigurationError("merge.when_not_matched must be 'insert_all' or 'ignore'")
    delete_when = spec.get("delete_when")
    if delete_when is not None:
        try:
            validate_predicate(str(delete_when))
        except ValueError as e:
            raise ConfigurationError(f"merge.delete_when: {e}") from e
    order_by = spec.get("dedupe_order_by")
    if order_by is not None and (not isinstance(order_by, str) or not order_by.strip()):
        raise ConfigurationError("merge.dedupe_order_by must be a column name")


class ParquetWriter(BaseSparkWriter):
    """Writer for Parquet format."""

    FORMAT = "parquet"


class CSVWriter(BaseSparkWriter):
    """Writer for CSV format."""

    FORMAT = "csv"

    def _prepare_write_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """Merge CSV-specific default options into config."""
        merged_options = {**CSV_WRITE_DEFAULTS, **config.get("options", {})}
        return {**config, "options": merged_options}


class JSONWriter(BaseSparkWriter):
    """Writer for JSON format."""

    FORMAT = "json"


class ORCWriter(BaseSparkWriter):
    """Writer for ORC format."""

    FORMAT = "orc"
