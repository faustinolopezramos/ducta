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
from typing import Any, Dict, Optional, cast

from loguru import logger  # type: ignore

try:
    from pyspark.sql import DataFrame  # type: ignore
    from pyspark.sql.functions import col, from_json  # type: ignore
    from pyspark.sql.types import StructType  # type: ignore
except ImportError:  # PySpark not installed (e.g. pure-Python test environments)
    DataFrame = Any  # type: ignore
    col = None  # type: ignore
    from_json = None  # type: ignore
    StructType = Any  # type: ignore

from ducta.spark_jvm import scala_suffix
from ducta.stream.constants import (
    STREAMING_BACKPRESSURE_DEFAULTS,
    STREAMING_FORMAT_CONFIGS,
    StreamingFormat,
)
from ducta.stream.context_utils import get_context_value
from ducta.stream.exceptions import StreamingConfigurationError, StreamingError
from ducta.stream.factories import StreamingHandlerFactory, spark_option_value

#: Column a parsed Kafka message carries when it did not match ``json_schema`` (not
#: JSON, or a value of the wrong type): the message as received. Null otherwise.
MALFORMED_COLUMN = "_ducta_malformed"

#: ``input.on_malformed`` of a Kafka source with ``parse_json``.
ON_MALFORMED_QUARANTINE = "quarantine"
ON_MALFORMED_FAIL = "fail"
ON_MALFORMED_KEEP = "keep"
ON_MALFORMED_CHOICES = (ON_MALFORMED_QUARANTINE, ON_MALFORMED_FAIL, ON_MALFORMED_KEEP)

#: Kafka columns kept next to the parsed ones.
_KAFKA_METADATA_COLUMNS = ("key", "timestamp", "topic", "partition", "offset", "headers")


SCHEMA_INFERENCE_CONF = "spark.sql.streaming.schemaInference"


def file_stream_schema_problem(input_config: Any, global_config: Any) -> Optional[str]:
    """Why a ``file_stream`` source cannot start for want of a schema; None when it can.

    Spark refuses to infer the schema of a streaming file source (unless
    ``spark.sql.streaming.schemaInference`` is on): it must be declared. Only the
    settings are read here (``stream plan`` starts no Spark); the reader also
    accepts a session whose own conf turns inference on.
    """
    if not isinstance(input_config, dict):
        return None
    if str(input_config.get("format") or "").strip().lower() != StreamingFormat.FILE_STREAM.value:
        return None
    if input_config.get("schema"):
        return None
    if str(input_config.get("file_format") or "parquet").strip().lower() == "text":
        return None  # one `value` column, nothing to infer
    gs = global_config if isinstance(global_config, dict) else {}
    spark_config = gs.get("spark_config") or {}
    if (
        isinstance(spark_config, dict)
        and str(spark_config.get(SCHEMA_INFERENCE_CONF, "")).strip().lower() == "true"
    ):
        return None
    where = input_config.get("dataset")
    place = f"schema: on the catalog dataset '{where}'" if where else "input.schema"
    return (
        "a file_stream source needs its schema (Spark does not infer it for a stream): "
        f"declare {place} as DDL, e.g. 'id INT, ts TIMESTAMP', or set "
        f"settings.spark_config.{SCHEMA_INFERENCE_CONF}: true (a cluster that already "
        "sets it starts anyway)"
    )


def malformed_policy(input_config: Any) -> Optional[str]:
    """What happens to a Kafka message that does not parse; None when nothing parses.

    Only a ``kafka`` source with ``parse_json`` and a ``json_schema`` parses its
    messages. ``quarantine`` (the default) sends such a message to the node's
    quarantine, ``fail`` stops the query at the first one, ``keep`` writes it with
    the fields it could not read as NULL (what Spark does on its own).
    """
    if not isinstance(input_config, dict):
        return None
    if str(input_config.get("format") or "").strip().lower() != StreamingFormat.KAFKA.value:
        return None
    if not BaseStreamingReader._coerce_bool(input_config.get("parse_json", False)):
        return None
    if not input_config.get("json_schema"):
        return None
    policy = input_config.get("on_malformed") or ON_MALFORMED_QUARANTINE
    return str(policy).strip().lower()


class _StreamingSparkMixin:
    """Helper mixin to access SparkSession from dict or object context."""

    @property
    def spark(self):
        ctx = getattr(self, "context", None)
        if ctx is None:
            raise StreamingError("Context is not set in streaming reader")
        spark = get_context_value(ctx, "spark")
        if spark is None:
            raise StreamingError("Spark session is not available in context")
        return spark

    def _spark_read_stream(self):
        return self.spark.readStream


class BaseStreamingReader(ABC, _StreamingSparkMixin):
    """Base class for streaming data readers."""

    FORMAT_NAME: str = "Unknown"

    def __init__(self, context):
        self.context = context

    @abstractmethod
    def read_stream(self, config: Dict[str, Any]) -> DataFrame:
        """Read streaming data and return a streaming DataFrame."""
        raise NotImplementedError

    @staticmethod
    def _coerce_bool(value: Any) -> bool:
        """Interpret a config flag that may be a bool or a string like 'false'."""
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    def _validate_options(self, config: Dict[str, Any], format_name: Optional[str] = None) -> None:
        """Validate required options for the streaming format."""
        try:
            format_key = format_name or self.FORMAT_NAME
            format_config = STREAMING_FORMAT_CONFIGS.get(format_key, {}) or {}
            required_options = format_config.get("required_options", []) or []
            provided_options = config.get("options", {}) or {}
            missing_options = [
                opt
                for opt in required_options
                if provided_options.get(opt) in (None, "") and config.get(opt) in (None, "")
            ]
            if missing_options:
                raise StreamingError(
                    f"Missing required options for {format_key}: {missing_options}"
                )
        except Exception as e:
            logger.error(
                f"Error validating options for {format_name or self.FORMAT_NAME}: {str(e)}"
            )
            raise

    def _backpressure_disabled(self) -> bool:
        """Read the global opt-out flag for default backpressure limits."""
        ctx = getattr(self, "context", None)
        try:
            gs = get_context_value(ctx, "global_config", {}) or {}
            return self._coerce_bool(gs.get("streaming_disable_backpressure_defaults", False))
        except Exception:  # noqa: BLE001 — falls back: the reader keeps Spark's own error
            return False

    def _merge_backpressure_defaults(
        self, options: Dict[str, Any], format_key: Optional[str] = None
    ) -> Dict[str, Any]:
        """Inject per-format backpressure limits for any option the user omitted.

        Caps micro-batch size to keep CPU flat during catch-up. User-provided
        values always win; honours the global opt-out flag.
        """
        defaults = STREAMING_BACKPRESSURE_DEFAULTS.get(format_key or self.FORMAT_NAME, {})
        if not defaults or self._backpressure_disabled():
            return options

        merged = dict(options or {})
        for opt, default_value in defaults.items():
            if merged.get(opt) is None:
                merged[opt] = default_value
                logger.debug(
                    "Applying default backpressure limit {}={} for format '{}'",
                    opt,
                    default_value,
                    format_key or self.FORMAT_NAME,
                )
        return merged

    def _apply_options(self, reader, options: Dict[str, Any]):
        """Safely apply reader.options, skipping None values; see ``spark_option_value``."""
        try:
            for key, value in (options or {}).items():
                if value is None:
                    continue
                reader = reader.option(str(key), spark_option_value(value))
            return reader
        except Exception as e:
            logger.error(f"Error applying options {list((options or {}).keys())}: {str(e)}")
            raise StreamingError(f"Failed to apply reader options: {str(e)}") from e

    def _ensure_schema(self, schema_cfg: Any) -> Optional["StructType"]:
        """Accept StructType or DDL string; return StructType or None."""
        if schema_cfg is None:
            return None
        try:
            if isinstance(StructType, type) and isinstance(schema_cfg, StructType):
                return schema_cfg
            if isinstance(schema_cfg, str):
                ddl_schema = schema_cfg.strip()
                if not ddl_schema:
                    return None

                from_ddl = getattr(StructType, "fromDDL", None)
                if callable(from_ddl):  # PySpark 4
                    return cast("StructType", from_ddl(ddl_schema))

                # Fallback for PySpark versions that do not expose StructType.fromDDL.
                return cast("StructType", self.spark.createDataFrame([], ddl_schema).schema)

            logger.warning("json_schema provided but not a StructType or DDL string; ignoring")
            return None
        except Exception as e:
            logger.error(f"Error parsing json_schema: {str(e)}")
            raise StreamingError(f"Failed to parse json_schema: {str(e)}") from e


class KafkaStreamingReader(BaseStreamingReader):
    """Streaming reader for Apache Kafka."""

    FORMAT_NAME = StreamingFormat.KAFKA.value

    def _augment_kafka_missing_datasource_message(self, error_message: str) -> str:
        """Provide actionable guidance when Spark Kafka connector is missing."""
        lower_msg = (error_message or "").lower()
        if "failed to find data source: kafka" not in lower_msg:
            return error_message

        spark_version = "3.5.0"
        try:
            detected = str(getattr(self.spark, "version", "")).strip()
            if detected:
                major_minor = ".".join(detected.split(".")[:2])
                spark_version = f"{major_minor}.0" if major_minor else detected
        except Exception:  # noqa: BLE001 — ignored: the reader keeps Spark's own error
            pass

        # Spark 4 is built for Scala 2.13: a _2.12 connector does not exist for it.
        package = (
            f"org.apache.spark:spark-sql-kafka-0-10_{scala_suffix(spark_version)}:{spark_version}"
        )
        # A local session gets this connector on its own (Context._get_spark_ml_config):
        # this is a cluster without it, or a PySpark whose version could not be read.
        return (
            f"{error_message}. Add the Kafka connector to the cluster, or to "
            f"settings.spark_config: 'spark.jars.packages: {package}', and restart the "
            "pipeline."
        )

    def read_stream(self, config: Dict[str, Any]) -> DataFrame:
        """Read from Kafka stream."""
        try:
            self._validate_options(config, self.FORMAT_NAME)
            options = config.get("options", {}) or {}

            bs = options.get("kafka.bootstrap.servers")
            logger.info(f"Creating Kafka streaming reader (bootstrap servers: {bs})")

            subscription_options = ["subscribe", "subscribePattern", "assign"]
            provided_subscriptions = [
                opt for opt in subscription_options if options.get(opt) not in (None, "")
            ]
            if len(provided_subscriptions) != 1:
                raise StreamingError(
                    f"Exactly one of {subscription_options} must be provided for Kafka stream"
                )

            reader = self._spark_read_stream().format("kafka")
            reader = self._apply_options(reader, self._merge_backpressure_defaults(options))
            streaming_df = reader.load()

            if self._coerce_bool(config.get("parse_json", False)):
                schema = self._ensure_schema(config.get("json_schema"))
                if schema:
                    streaming_df = self._parse_json(streaming_df, schema, malformed_policy(config))
                else:
                    logger.warning("parse_json=True but no valid json_schema provided")

            return cast(DataFrame, streaming_df)

        except StreamingError:
            raise
        except Exception as e:
            original = str(e)
            enriched = self._augment_kafka_missing_datasource_message(original)
            logger.error(f"Error creating Kafka streaming reader: {enriched}")
            raise StreamingError(f"Failed to create Kafka stream: {enriched}") from e

    @staticmethod
    def _parse_json(streaming_df: DataFrame, schema: Any, policy: Optional[str]) -> DataFrame:
        """The message ``value`` as the schema's columns, next to the Kafka columns.

        A Kafka column whose name is also a field of the schema is left out.

        Spark's ``from_json`` turns a message it cannot read into NULLs without a
        word. With ``quarantine`` the message is kept whole in ``_ducta_malformed``
        (Spark's corrupt-record column) for the micro-batch sink to divert; with
        ``fail`` the query stops on it (``FAILFAST``).
        """
        from pyspark.sql import functions as F  # type: ignore
        from pyspark.sql.types import StringType, StructField  # type: ignore

        value = F.col("value").cast("string")
        if policy == ON_MALFORMED_FAIL:
            parsed = F.from_json(value, schema, {"mode": "FAILFAST"})
        elif policy == ON_MALFORMED_QUARANTINE:
            with_raw = StructType(
                list(schema.fields) + [StructField(MALFORMED_COLUMN, StringType())]
            )
            parsed = F.from_json(
                value,
                with_raw,
                {"mode": "PERMISSIVE", "columnNameOfCorruptRecord": MALFORMED_COLUMN},
            )
        else:  # keep: Spark's own PERMISSIVE parse
            parsed = F.from_json(value, schema)
        fields = [f"data.{_quote(name)}" for name in schema.fieldNames()]
        # A message field wins over the Kafka column of the same name (a JSON `key`
        # or `timestamp`): selecting both would make two columns of one name.
        own = {name.lower() for name in schema.fieldNames()}
        metadata = [
            c for c in _KAFKA_METADATA_COLUMNS if c in streaming_df.columns and c not in own
        ]
        selected = streaming_df.select(
            parsed.alias("data"),
            value.alias("_ducta_value"),
            *[F.col(c).cast("string") if c == "key" else F.col(c) for c in metadata],
        )
        columns = [F.col(f) for f in fields] + [F.col(c) for c in metadata]
        if policy == ON_MALFORMED_QUARANTINE:
            # A message that is not even JSON leaves the whole struct NULL (an empty
            # one too); a null value is a Kafka tombstone, not a malformed message.
            malformed = (
                F.when(
                    F.col("_ducta_value").isNotNull() & F.col("data").isNull(),
                    F.col("_ducta_value"),
                )
                .otherwise(F.col(f"data.{MALFORMED_COLUMN}"))
                .alias(MALFORMED_COLUMN)
            )
            columns.append(malformed)
        return cast(DataFrame, selected.select(*columns))


def _quote(name: str) -> str:
    return "`" + str(name).replace("`", "``") + "`"


class DeltaStreamingReader(BaseStreamingReader):
    """Streaming reader for Delta Lake tables.

    A plain read streams the table's appended data. Set
    ``input.options.readChangeFeed: true`` to stream its change data feed
    instead; only then does ``auto_enable_cdf`` (default true) turn the feed on
    for a table that lacks it. A read never touches the source table otherwise.
    """

    FORMAT_NAME = StreamingFormat.DELTA_STREAM.value

    def read_stream(self, config: Dict[str, Any]) -> DataFrame:
        try:
            self._validate_options(config, self.FORMAT_NAME)
            options = dict(config.get("options", {}) or {})
            path = config.get("path")

            if not path:
                raise StreamingError(f"{self.FORMAT_NAME} requires 'path' in config")

            path_str = str(path)

            # The source table is only altered when the change feed was asked
            # for: enabling CDF is a write to a table this node merely reads, and
            # the ``startingVersion=latest`` it implies would skip every row the
            # table already holds on a plain read.
            if self._coerce_bool(options.get("readChangeFeed", False)) and self._coerce_bool(
                config.get("auto_enable_cdf", True)
            ):
                self._ensure_cdf_enabled(path_str, options)

            logger.info(f"Creating Delta streaming reader with options: {list(options.keys())}")

            reader = self._spark_read_stream().format("delta")
            reader = self._apply_options(reader, self._merge_backpressure_defaults(options))
            return cast(DataFrame, reader.load(path_str))

        except StreamingError:
            raise
        except Exception as e:
            logger.error(f"Error creating Delta streaming reader: {str(e)}")
            raise StreamingError(f"Failed to create Delta stream: {str(e)}") from e

    def _ensure_cdf_enabled(self, path: str, options: dict) -> None:
        """Enable CDF on an existing Delta table if it was created without it.

        Called only for ``readChangeFeed`` reads. When CDF was not active for
        historical versions, also injects startingVersion=latest so the reader
        skips non-CDF history and starts clean from the current table state.
        """
        try:
            from delta.tables import DeltaTable  # type: ignore
        except ImportError:
            return

        import os

        spark = self.spark
        try:
            # Avoid issues with relative paths in ALTER TABLE statements.
            if "://" not in str(path) and not os.path.isabs(path):
                path = os.path.abspath(path)

            if not DeltaTable.isDeltaTable(spark, path):
                return  # table doesn't exist yet — nothing to do

            detail = DeltaTable.forPath(spark, path).detail().collect()[0]
            properties = detail["properties"] or {}
            cdf_on = str(properties.get("delta.enableChangeDataFeed", "false")).lower() == "true"

            if not cdf_on:
                logger.warning(
                    "Delta table at '{}' has no CDF history. "
                    "Enabling CDF and starting from latest version.",
                    path,
                )
                # Escape backticks (double them, the standard Spark SQL escape for
                # backtick-quoted identifiers) so a path containing one cannot break
                # out of the identifier and inject arbitrary SQL into this statement.
                escaped_path = path.replace("`", "``")
                spark.sql(
                    f"ALTER TABLE delta.`{escaped_path}` "
                    f"SET TBLPROPERTIES ('delta.enableChangeDataFeed' = 'true')"
                )
                # Don't try to replay history that was never CDF-tracked.
                if "startingVersion" not in options and "startingTimestamp" not in options:
                    options["startingVersion"] = "latest"
        except Exception as e:  # noqa: BLE001 — logged: the reader keeps Spark's own error
            # This failure is easy to miss: the caller proceeds to start the
            # stream regardless, but CDF is still disabled on the table and
            # `startingVersion=latest` (meant to skip non-CDF history) was
            # never set — the stream may replay old, non-CDF-tracked history
            # under change-data-feed read semantics, producing unexpected
            # rows/columns rather than a clean failure.
            logger.warning(
                "Could not auto-enable CDF on Delta table at '{}': {}. The stream will "
                "proceed with CDF still disabled on this table — it may read historical, "
                "non-CDF-tracked versions under change-data-feed semantics. Enable CDF "
                "manually (ALTER TABLE ... SET TBLPROPERTIES "
                "('delta.enableChangeDataFeed' = 'true')) or set startingVersion/"
                "startingTimestamp explicitly to avoid this.",
                path,
                e,
            )


class FileStreamReader(BaseStreamingReader):
    """Streaming reader for file-based sources (JSON, CSV, Parquet, Text, etc.)."""

    FORMAT_NAME = StreamingFormat.FILE_STREAM.value

    def _session_infers_schema(self) -> bool:
        """Whether the session already infers stream schemas (a cluster's own conf)."""
        try:
            value = self.spark.conf.get(SCHEMA_INFERENCE_CONF, "false")
        except Exception:  # noqa: BLE001 — no session yet: settings decide
            return False
        return str(value).strip().lower() == "true"

    def read_stream(self, config: Dict[str, Any]) -> DataFrame:
        """Read from a file stream source."""
        try:
            self._validate_options(config, self.FORMAT_NAME)
            options = config.get("options", {}) or {}
            # `input.path` is what the project schema documents; `input.options.path`
            # is the older spelling. Only the latter used to be read.
            path = config.get("path") or options.get("path")
            if not path:
                raise StreamingError(f"{self.FORMAT_NAME} requires 'input.path'")

            problem = file_stream_schema_problem(
                config, get_context_value(self.context, "global_config", {}) or {}
            )
            if problem and not self._session_infers_schema():
                raise StreamingConfigurationError(
                    problem[0].upper() + problem[1:], config_section="input.schema"
                )

            file_format = config.get("file_format", "parquet")

            logger.debug(f"Creating file stream reader (format={file_format}, path={path})")

            reader = self._spark_read_stream().format(str(file_format))

            reader_options = {k: v for k, v in options.items() if k != "path"}
            reader = self._apply_options(reader, self._merge_backpressure_defaults(reader_options))

            schema = self._ensure_schema(config.get("schema"))
            if schema:
                reader = reader.schema(schema)

            return cast(DataFrame, reader.load(str(path)))

        except StreamingError:
            raise
        except Exception as e:
            logger.error(f"Error creating file stream reader: {str(e)}")
            raise StreamingError(f"Failed to create file stream: {str(e)}") from e


class KinesisStreamingReader(BaseStreamingReader):
    """Streaming reader for Amazon Kinesis."""

    FORMAT_NAME = StreamingFormat.KINESIS.value

    def read_stream(self, config: Dict[str, Any]) -> DataFrame:
        try:
            self._validate_options(config, self.FORMAT_NAME)
            options = config.get("options", {}) or {}

            stream_name = options.get("streamName")
            region = options.get("region")

            logger.info(
                f"Creating Kinesis streaming reader (stream={stream_name}, region={region})"
            )

            reader = self._spark_read_stream().format("kinesis")
            reader = self._apply_options(reader, self._merge_backpressure_defaults(options))
            return cast(DataFrame, reader.load())

        except StreamingError:
            raise
        except Exception as e:
            message = str(e)
            if "failed to find data source: kinesis" in message.lower():
                message += (
                    ". Spark has no built-in Kinesis source: add a connector that "
                    "provides the 'kinesis' format to global_config.spark_config "
                    "('spark.jars.packages') before using it"
                )
            logger.error(f"Error creating Kinesis streaming reader: {message}")
            raise StreamingError(f"Failed to create Kinesis stream: {message}") from e


class RateStreamingReader(BaseStreamingReader):
    """Streaming reader for Spark's built-in ``rate`` source (synthetic rows).

    Generates ``timestamp`` and ``value`` columns at ``rowsPerSecond``. Handy for
    trying a pipeline, a transform or a sink without any external system.
    """

    FORMAT_NAME = StreamingFormat.RATE.value

    def read_stream(self, config: Dict[str, Any]) -> DataFrame:
        try:
            self._validate_options(config, self.FORMAT_NAME)
            options = config.get("options", {}) or {}
            logger.info(f"Creating rate streaming reader with options: {list(options.keys())}")
            reader = self._apply_options(self._spark_read_stream().format("rate"), options)
            return cast(DataFrame, reader.load())
        except StreamingError:
            raise
        except Exception as e:
            logger.error(f"Error creating rate streaming reader: {str(e)}")
            raise StreamingError(f"Failed to create rate stream: {str(e)}") from e


class SocketStreamingReader(BaseStreamingReader):
    """Streaming reader for Spark's built-in ``socket`` source (text lines over TCP).

    For development only: Spark documents it as not fault tolerant.
    """

    FORMAT_NAME = StreamingFormat.SOCKET.value

    def read_stream(self, config: Dict[str, Any]) -> DataFrame:
        try:
            self._validate_options(config, self.FORMAT_NAME)
            options = config.get("options", {}) or {}
            logger.warning(
                "Socket source is for development only: it is not fault tolerant and "
                "cannot resume from a checkpoint"
            )
            reader = self._apply_options(self._spark_read_stream().format("socket"), options)
            return cast(DataFrame, reader.load())
        except StreamingError:
            raise
        except Exception as e:
            logger.error(f"Error creating socket streaming reader: {str(e)}")
            raise StreamingError(f"Failed to create socket stream: {str(e)}") from e


class StreamingReaderFactory(StreamingHandlerFactory):
    """Factory for creating streaming data readers."""

    _KIND = "reader"
    _BASE_CLASS = BaseStreamingReader

    def _register_builtin_classes(self) -> None:
        """Register built-in reader classes without instantiating them."""
        self._classes = {
            StreamingFormat.KAFKA.value: (KafkaStreamingReader, (), {}),
            StreamingFormat.DELTA_STREAM.value: (DeltaStreamingReader, (), {}),
            StreamingFormat.FILE_STREAM.value: (FileStreamReader, (), {}),
            StreamingFormat.KINESIS.value: (KinesisStreamingReader, (), {}),
            StreamingFormat.RATE.value: (RateStreamingReader, (), {}),
            StreamingFormat.SOCKET.value: (SocketStreamingReader, (), {}),
            # The default FormatPolicy lists "delta" as a streaming input; it
            # means the same source as "delta_stream".
            "delta": (DeltaStreamingReader, (), {}),
        }

    def get_reader(self, format_name: str) -> BaseStreamingReader:
        """Get streaming reader for specified format."""
        return cast(BaseStreamingReader, self.get(format_name))
