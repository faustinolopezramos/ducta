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

import threading
import time
from functools import lru_cache
from inspect import Parameter, Signature, signature
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

from loguru import logger  # type: ignore

try:
    from pyspark.sql import DataFrame  # type: ignore
    from pyspark.sql.streaming import StreamingQuery  # type: ignore

    SPARK_TYPES_AVAILABLE = True
except ImportError:  # PySpark not installed (e.g. pure-Python test environments)
    DataFrame = Any  # type: ignore
    StreamingQuery = Any  # type: ignore
    #: Whether the names above are real classes. They double as type annotations
    #: and, historically, as ``isinstance`` targets — but ``typing.Any`` cannot be
    #: used with ``isinstance``: it raises ``TypeError: typing.Any cannot be used
    #: with isinstance()``. Any code that wants a *runtime* check must consult
    #: this flag (or use :func:`looks_like_dataframe`) rather than the name.
    SPARK_TYPES_AVAILABLE = False


try:
    import pyspark.sql.functions as _f  # type: ignore
except ImportError:
    _f = None  # type: ignore

from ducta.stream.checkpoints import CheckpointManager
from ducta.stream.constants import DEFAULT_STREAMING_CONFIG, StreamingOutputMode
from ducta.stream.context_utils import configured_transform_modules, get_active_env
from ducta.stream.exceptions import (
    StreamingConfigurationError,
    StreamingError,
    StreamingQueryError,
    StreamingTimeoutError,
    create_error_context,
    handle_streaming_error,
)
from ducta.stream.readers import StreamingReaderFactory
from ducta.stream.trigger_scheduler import TriggerScheduler
from ducta.stream.validators import StreamingValidator
from ducta.stream.writers import StreamingWriterFactory


def looks_like_dataframe(value: Any) -> bool:
    """Whether *value* is a Spark DataFrame, without requiring pyspark to be importable.

    Prefers a real ``isinstance`` check. When pyspark is absent there is no class
    to check against, so it falls back to the structural signature a streaming
    DataFrame must have — which is what the caller actually depends on. The
    alternative (skipping validation entirely) would let a transformation that
    returns the wrong thing fail much later, inside Spark, with an unrelated
    message.
    """
    if value is None:
        return False
    if SPARK_TYPES_AVAILABLE:
        return isinstance(value, DataFrame)
    return hasattr(value, "writeStream") or (
        hasattr(value, "schema") and hasattr(value, "isStreaming")
    )


def is_query_active(query: Any) -> bool:
    """Whether a streaming query is currently active, tolerant of query
    objects that don't expose a callable ``isActive`` (e.g. test doubles).

    Shared by :class:`StreamingQueryManager` and
    :class:`~ducta.stream.health.QueryHealthMonitor`, which
    previously each carried an independent copy of this same check.
    """
    is_active = getattr(query, "isActive", None)
    if callable(is_active):
        try:
            return bool(is_active())
        except Exception as e:  # noqa: BLE001 — logged: one query's failure must not stop the stream manager
            logger.debug(f"Error checking query active state: {e}")
            return False
    return bool(is_active) if is_active is not None else False


def get_query_exception(query: Any) -> Optional[Exception]:
    """Safely retrieve a streaming query's terminating exception, if any.

    Shared by :class:`~ducta.stream.health.QueryHealthMonitor` and
    :class:`~ducta.stream.pipeline_manager.StreamingPipelineManager`, which
    previously each carried an independent copy of this same "call
    query.exception() if callable, else use the attribute" logic.
    """
    try:
        exc_attr = getattr(query, "exception", None)
        if exc_attr is None:
            return None
        return cast(Optional[Exception], exc_attr() if callable(exc_attr) else exc_attr)
    except Exception:  # noqa: BLE001 — falls back: one query's failure must not stop the stream manager
        return None


DEFAULT_PROCESSING_TIME_INTERVAL = "10 seconds"


@lru_cache(maxsize=256)
def _signature_cached(func: Callable) -> Signature:
    return signature(func)


def _cached_signature(func: Callable) -> Signature:
    """Cache inspect.signature results to avoid repeated introspection per batch.

    ``lru_cache`` needs a hashable key; a callable object that defines ``__eq__``
    without ``__hash__`` is not, and is inspected uncached rather than rejected.
    """
    try:
        return _signature_cached(func)
    except TypeError:
        return signature(func)


def single_spec(node_config: Dict[str, Any], singular: str) -> Any:
    """The node's one ``input`` / ``output`` config.

    A node may spell it ``input`` or ``inputs`` (likewise ``output``/``outputs``),
    the latter as a one-element list; the validator rejects longer ones, since a
    streaming query has exactly one source and one sink.
    """
    value = node_config.get(singular)
    if not value:
        value = node_config.get(f"{singular}s")
    if isinstance(value, list):
        return value[0] if len(value) == 1 else None
    return value


_TIMESTAMP_CASTABLE_TYPES = frozenset(
    {
        "timestamp",
        "timestamp_ntz",
        "date",
        "string",
        "long",
        "bigint",
        "int",
        "integer",
        "double",
        "float",
        "decimal",
    }
)


def register_entry_point(registry: Any, key: str) -> Optional[str]:
    """A node's ``run: module:function``: import it and register it under that key.

    Nothing to do for a key without ``:`` (a name some module registered). Returns
    the problem when the function cannot be imported, for the "not registered" error.
    """
    import importlib
    import os
    import sys

    module_path, sep, name = key.partition(":")
    if not sep or not module_path or not name:
        return None
    cwd = os.getcwd()
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    try:
        function = getattr(importlib.import_module(module_path), name)
    except Exception as exc:  # noqa: BLE001 — reported as the reason the lookup missed
        return f"run '{key}' could not be imported: {exc}"
    if not callable(function):
        return f"run '{key}' is not a function"
    registry.register(key, function)
    return None


class _KeyedTransformationStore:
    """Thread-safe key->callable store with validation.

    The core logic behind ``TransformationRegistry``.
    """

    def __init__(self) -> None:
        self._store: Dict[str, Callable[..., DataFrame]] = {}
        self._lock = threading.Lock()

    def register(self, key: str, func: Callable[..., DataFrame], *, label: str) -> None:
        if not key or not isinstance(key, str):
            raise ValueError("Transformation key must be a non-empty string")
        if not key.strip():
            raise ValueError("Transformation key cannot be whitespace only")
        if not callable(func):
            raise TypeError(f"Transformation must be callable, got {type(func).__name__}")
        with self._lock:
            if key in self._store:
                logger.warning(f"Overwriting existing transformation: {key}")
            self._store[key] = func
            logger.debug(f"Registered transformation ({label}): {key}")

    def get(self, key: str) -> Callable[..., DataFrame]:
        with self._lock:
            if key not in self._store:
                available = sorted(self._store.keys())
                raise ValueError(
                    f"Transformation '{key}' not registered. Available transformations: {available}"
                )
            return self._store[key]

    def list(self) -> List[str]:
        with self._lock:
            return sorted(self._store.keys())

    def unregister(self, key: str) -> bool:
        with self._lock:
            if key in self._store:
                del self._store[key]
                return True
            return False

    def clear(self, *, label: str) -> None:
        with self._lock:
            self._store.clear()
            logger.debug(f"Cleared all transformations ({label})")


class TransformationRegistry:
    """
    Secure registry for streaming transformations.
    """

    def __init__(self) -> None:
        """Create an isolated registry instance with its own state."""
        self._local = _KeyedTransformationStore()

    # ---- instance methods (isolated state) ----

    def register(self, key: str, func: Callable[..., DataFrame]) -> None:  # noqa: F811
        """Register a transformation function in this isolated registry instance."""
        self._local.register(key, func, label="instance")

    def get(self, key: str) -> Callable[..., DataFrame]:  # noqa: F811
        """Get a transformation from this isolated registry instance."""
        return self._local.get(key)

    def list_transformations(self) -> List[str]:  # noqa: F811
        """List all transformations in this isolated registry instance."""
        return self._local.list()

    def unregister(self, key: str) -> bool:  # noqa: F811
        """Unregister a transformation. Returns True if existed."""
        return self._local.unregister(key)

    def clear(self) -> None:  # noqa: F811
        """Clear all transformations in this isolated registry instance."""
        self._local.clear(label="instance")


class StreamingQueryManager:
    """
    Manages individual streaming queries with lifecycle and configuration.
    """

    def __init__(
        self,
        context,
        validator: Optional[StreamingValidator] = None,
        progress_sink: Optional[Any] = None,
    ):
        """
        Initialize the StreamingQueryManager.
        """
        self.context = context
        self.reader_factory = StreamingReaderFactory(context)
        self.writer_factory = StreamingWriterFactory(context)
        policy = getattr(context, "format_policy", None)
        self.validator = validator or StreamingValidator(policy)
        self.transformation_registry = TransformationRegistry()
        # function.module values whose register_transforms() already ran.
        self._registered_transform_modules: set = set()
        # Optional StreamingProgressSink used to make the "adaptive" trigger
        # consult historical batch durations from prior runs of a query.
        self.progress_sink = progress_sink
        # Checkpoint resolution/reservation and trigger scheduling live in their
        # own collaborators (composition, not inheritance); this class keeps only
        # query lifecycle concerns and delegates the rest.
        self.checkpoint_manager = CheckpointManager(context)
        self.trigger_scheduler = TriggerScheduler(context, self.validator, progress_sink)
        # Serializes the conf-set + query .start() window so each streaming
        # query captures its own per-query shuffle.partitions / scheduler pool
        # instead of racing with other concurrent starts on the shared session.
        self._query_start_lock = threading.Lock()

        active_env = get_active_env(self.context)
        if active_env:
            logger.debug(f"StreamingQueryManager initialized for environment: '{active_env}'")
        self.active_environment = active_env

        self._active_queries: Dict[str, Dict[str, Any]] = {}  # Track active queries
        self._active_queries_lock = threading.Lock()
        #: Called as ``(pipeline_name, execution_id, stats)`` after each micro-batch
        #: of a node written through ``foreachBatch`` (see ducta.stream.micro_batch).
        self.batch_listener: Optional[Callable[[str, str, Dict[str, Any]], None]] = None

    def _on_micro_batch(self, pipeline_name: str, execution_id: str, stats: Dict[str, Any]) -> None:
        listener = self.batch_listener
        if listener is not None:
            listener(pipeline_name, execution_id, stats)

    def _is_query_active(self, query: Optional[StreamingQuery]) -> bool:
        """Check if a streaming query is currently active."""
        return is_query_active(query)

    def _get_query_name(self, query: StreamingQuery) -> Optional[str]:
        """Get the name of a streaming query."""
        return getattr(query, "name", getattr(query, "queryName", None))

    def _get_query_id(self, query: Optional[StreamingQuery]) -> Optional[str]:
        """Get the unique identifier of a streaming query."""
        query_id = getattr(query, "id", None)
        return str(query_id) if query_id is not None else None

    @handle_streaming_error
    def create_and_start_query(
        self, node_config: Dict[str, Any], execution_id: str, pipeline_name: str
    ) -> StreamingQuery:
        """
        Create and start a streaming query from node configuration.
        """
        try:
            self.validator.validate_streaming_node_config(node_config)

            node_name = node_config.get("name", "unknown")
            logger.debug(f"Creating streaming query for node '{node_name}'")

            input_df = self._load_streaming_input(node_config)
            models, serving = self._serving_model(node_config)
            transformed_df = self._apply_transformations(input_df, node_config, serving)
            transformed_df = self._prepare_for_sink(transformed_df, node_config)
            query, checkpoint_location = self._configure_and_start_query(
                transformed_df, node_config, execution_id, pipeline_name
            )

            query_key = f"{pipeline_name}:{execution_id}:{node_name}"
            # Move checkpoint from reserved to active_queries in a single lock acquisition
            # so the slot is never simultaneously unclaimed.
            with self._active_queries_lock:
                self._active_queries[query_key] = {
                    "query": query,
                    "node_config": node_config,
                    "start_time": time.time(),
                    "execution_id": execution_id,
                    "pipeline_name": pipeline_name,
                    "node_name": node_name,
                    "resolved_checkpoint": checkpoint_location,
                    # Pinned for the query's lifetime; a restart resolves it again.
                    "model": serving.evidence() if serving is not None else None,
                    "model_cache": models,
                }
                self.checkpoint_manager.discard_reservation(checkpoint_location)

            qid = self._get_query_id(query)
            qname = self._get_query_name(query) or node_name
            logger.debug(f"Streaming query '{qname}' started with ID: {qid}")
            return query

        except Exception as e:
            context = create_error_context(
                operation="create_and_start_query",
                component="StreamingQueryManager",
                node_name=node_config.get("name", "unknown"),
                execution_id=execution_id,
                pipeline_name=pipeline_name,
            )

            if isinstance(e, StreamingError):
                e.add_context("operation_context", context)
                raise
            else:
                raise StreamingQueryError(
                    f"Failed to create streaming query: {str(e)}",
                    context=context,
                    cause=e,
                ) from e

    def _load_streaming_input(self, node_config: Dict[str, Any]) -> DataFrame:
        """
        Load streaming input DataFrame with error handling.
        """
        try:
            input_config = single_spec(node_config, "input")
            if not input_config:
                raise StreamingConfigurationError(
                    "Streaming node must have input configuration",
                    config_section="input",
                )

            format_type = input_config.get("format")
            if not format_type:
                raise StreamingConfigurationError(
                    "Streaming input must specify format", config_section="input.format"
                )

            reader = self.reader_factory.get_reader(format_type)

            streaming_df = reader.read_stream(input_config)

            streaming_block = node_config.get("streaming", {}) or {}
            watermark_config = streaming_block.get("watermark")
            if watermark_config:
                streaming_df = self._apply_watermark(streaming_df, watermark_config)

            return streaming_df

        except Exception as e:
            logger.error(f"Error loading streaming input: {str(e)}")
            if isinstance(e, StreamingError):
                raise
            else:
                raise StreamingError(
                    f"Failed to load streaming input: {str(e)}",
                    error_code="INPUT_LOAD_ERROR",
                    cause=e,
                ) from e

    def _apply_watermark(
        self, streaming_df: DataFrame, watermark_config: Dict[str, Any]
    ) -> DataFrame:
        """
        Apply watermark on the streaming DataFrame using provided config.
        """
        try:
            timestamp_col = watermark_config.get("column")
            delay_threshold = watermark_config.get("delay", DEFAULT_PROCESSING_TIME_INTERVAL)

            if not timestamp_col:
                raise StreamingConfigurationError(
                    "Watermark configuration must specify 'column'",
                    config_section="watermark.column",
                )

            if timestamp_col not in streaming_df.columns:
                available_cols = streaming_df.columns
                raise StreamingConfigurationError(
                    f"Watermark column '{timestamp_col}' not found in DataFrame. Available columns: {available_cols}",
                    config_section="watermark.column",
                    config_value=timestamp_col,
                )

            dtype = dict(streaming_df.dtypes).get(timestamp_col, "unknown")
            if dtype not in ("timestamp", "date"):
                # Reject types that Spark cannot cast to timestamp — fail early with a
                # clear error rather than letting the lazy Spark plan fail at query start.
                base_dtype = dtype.split("(")[0].lower()  # strip precision, e.g. "decimal(10,2)"
                if base_dtype not in _TIMESTAMP_CASTABLE_TYPES:
                    raise StreamingConfigurationError(
                        f"Watermark column '{timestamp_col}' has type '{dtype}' which cannot be cast "
                        f"to timestamp. Use a string, numeric, or temporal column.",
                        config_section="watermark.column",
                        config_value=timestamp_col,
                        context={
                            "column": timestamp_col,
                            "detected_type": dtype,
                            "castable_types": sorted(_TIMESTAMP_CASTABLE_TYPES),
                        },
                    )
                logger.warning(
                    f"Watermark column '{timestamp_col}' has type '{dtype}', casting to timestamp"
                )
                try:
                    streaming_df = streaming_df.withColumn(
                        timestamp_col, _f.col(timestamp_col).cast("timestamp")
                    )
                except Exception as e:
                    raise StreamingError(
                        f"Failed to cast watermark column '{timestamp_col}' to timestamp: {str(e)}",
                        error_code="WATERMARK_CAST_ERROR",
                        cause=e,
                    ) from e

            logger.info(
                f"Applying watermark on column '{timestamp_col}' with delay '{delay_threshold}'"
            )
            return streaming_df.withWatermark(timestamp_col, delay_threshold)

        except Exception as e:
            logger.error(f"Error applying watermark: {str(e)}")
            if isinstance(e, StreamingError):
                raise
            else:
                raise StreamingError(
                    f"Failed to apply watermark: {str(e)}",
                    error_code="WATERMARK_ERROR",
                    cause=e,
                ) from e

    def _prepare_for_sink(self, df: DataFrame, node_config: Dict[str, Any]) -> DataFrame:
        """What the sink needs from the node's output, checked before the query starts.

        A node quarantining malformed Kafka messages needs ``_ducta_malformed`` to
        reach its sink: a transform that drops it would let them through as NULLs.
        A Kafka sink needs a ``value`` column: without one the row becomes its JSON.
        """
        from ducta.stream.micro_batch import quarantines_malformed
        from ducta.stream.readers import MALFORMED_COLUMN
        from ducta.stream.writers import kafka_payload

        columns = list(getattr(df, "columns", []) or [])
        if quarantines_malformed(node_config) and columns and MALFORMED_COLUMN not in columns:
            raise StreamingConfigurationError(
                f"Stream node '{node_config.get('name', 'unknown')}' quarantines malformed "
                f"Kafka messages, but its transform drops the '{MALFORMED_COLUMN}' column "
                "that marks them. Keep that column in the transform's output, or set "
                "input.on_malformed: fail (stop on one) or keep (write it with NULLs).",
                config_section="input.on_malformed",
            )
        output = single_spec(node_config, "output")
        if (
            isinstance(output, dict)
            and str(output.get("format") or "").lower() == "kafka"
            and columns
            and "value" not in columns
        ):
            logger.info(
                "Stream node '{}' writes to Kafka without a 'value' column: each row is "
                "sent as the JSON of its columns",
                node_config.get("name", "unknown"),
            )
            return cast(DataFrame, kafka_payload(df))
        return df

    def _serving_model(self, node_config: Dict[str, Any]) -> Tuple[Any, Any]:
        """The node's ``model:``, resolved and loaded for this query (None without one)."""
        if not node_config.get("model"):
            return None, None
        from ducta.mlrun.serving import model_cache_for

        models = model_cache_for(self.context)
        serving = models.get(node_config["model"])
        logger.info(
            "Streaming node '{}' scores with model '{}' v{} until the query restarts",
            node_config.get("name", "unknown"),
            serving.resolved.name,
            serving.resolved.version,
        )
        return models, serving

    def forget_execution(self, execution_id: str) -> None:
        """Drop the bookkeeping of an execution's queries that are no longer running."""
        with self._active_queries_lock:
            for key in [
                k
                for k, info in self._active_queries.items()
                if info.get("execution_id") == execution_id
                and not self._is_query_active(info.get("query"))
            ]:
                del self._active_queries[key]

    def served_models(self, execution_id: str) -> Dict[str, Dict[str, Any]]:
        """node name → the model its running query scores with."""
        with self._active_queries_lock:
            return {
                info["node_name"]: info["model"]
                for info in self._active_queries.values()
                if info.get("execution_id") == execution_id and info.get("model")
            }

    def _apply_transformations(
        self, input_df: DataFrame, node_config: Dict[str, Any], serving: Any = None
    ) -> DataFrame:
        """
        Apply transformations to the streaming DataFrame with error handling.
        """
        try:
            function_config = node_config.get("function")
            if isinstance(function_config, str):
                # `stream.transform: <name>` - the short form the schema accepts.
                function_config = {"key": function_config}
            if not function_config:
                if serving is not None:
                    from ducta.mlrun.serving import score

                    logger.info("No transformation function: scoring with the built-in scorer")
                    return cast(DataFrame, score(input_df, serving))
                logger.debug("No transformation function specified, using input DataFrame as-is")
                return input_df

            transform_func = self._get_transform_function(function_config)
            function_params = function_config.get("params")
            ml_context = None
            if serving is not None:
                from ducta.core.ml_context import MLNodeContext

                ml_context = MLNodeContext(
                    model=serving.model,
                    model_ref=serving,
                    node_config=node_config,
                    spark=getattr(input_df, "sparkSession", None),
                )

            try:
                transformed_df = self._call_transform_function(
                    transform_func, input_df, function_params, ml_context
                )
            except StreamingError:
                raise
            except Exception as e:
                raise StreamingError(
                    f"Error executing transformation function: {str(e)}",
                    error_code="TRANSFORMATION_ERROR",
                    context={
                        "function_callable": str(transform_func),
                        "params_provided": bool(function_params),
                    },
                    cause=e,
                ) from e

            # `looks_like_dataframe`, not `isinstance(transformed_df, DataFrame)`:
            # when pyspark is absent that name is `typing.Any`, and isinstance
            # against it raises TypeError. The TypeError was then swallowed by
            # the outer handler and re-reported as a generic
            # "Failed to apply transformation", so a perfectly valid transform
            # looked like a transform failure.
            if not looks_like_dataframe(transformed_df):
                raise StreamingError(
                    f"Transformation function must return a DataFrame, got {type(transformed_df)}",
                    error_code="INVALID_RETURN_TYPE",
                    context={
                        "return_type": str(type(transformed_df)),
                    },
                )

            logger.debug("Transformation applied successfully")
            return transformed_df

        except Exception as e:
            logger.error(f"Error applying transformation: {str(e)}")
            if isinstance(e, StreamingError):
                raise
            else:
                raise StreamingError(
                    f"Failed to apply transformation: {str(e)}",
                    error_code="TRANSFORMATION_FAILURE",
                    cause=e,
                ) from e

    def _call_transform_function(
        self,
        transform_func: Callable[..., DataFrame],
        input_df: DataFrame,
        params: Optional[Dict[str, Any]],
        ml_context: Any = None,
    ) -> DataFrame:
        """Call a transformation with whichever signature it declares.

        Supported forms:
        - fn(df)
        - fn(df, params)
        - either with an ``ml_context`` keyword, which a node with ``model:`` fills
          (``ml_context.model``, ``ml_context.model_ref``)
        """
        safe_params = params if isinstance(params, dict) else {}

        try:
            func_signature = _cached_signature(transform_func)
        except Exception as e:
            raise StreamingError(
                f"Cannot inspect transformation signature: {str(e)}",
                error_code="INVALID_FUNCTION_SIGNATURE",
                context={"function_callable": str(transform_func)},
                cause=e,
            ) from e

        positional_params = [
            p
            for p in func_signature.parameters.values()
            if p.kind
            in (
                Parameter.POSITIONAL_ONLY,
                Parameter.POSITIONAL_OR_KEYWORD,
            )
            and p.name != "ml_context"
        ]
        extra: Dict[str, Any] = {}
        if ml_context is not None:
            if "ml_context" in func_signature.parameters or any(
                p.kind == Parameter.VAR_KEYWORD for p in func_signature.parameters.values()
            ):
                extra["ml_context"] = ml_context
            else:
                logger.warning(
                    "Streaming node has a model but its transform takes no ml_context "
                    "parameter; add `ml_context=None` to receive it"
                )

        has_var_positional = any(
            p.kind == Parameter.VAR_POSITIONAL for p in func_signature.parameters.values()
        )

        if not positional_params and not has_var_positional:
            raise StreamingError(
                "Transformation function must accept at least one DataFrame argument",
                error_code="INVALID_FUNCTION_SIGNATURE",
                context={"function_callable": str(transform_func)},
            )

        if len(positional_params) > 2 and not has_var_positional:
            raise StreamingError(
                "Transformation function must accept one or two positional arguments",
                error_code="INVALID_FUNCTION_SIGNATURE",
                context={
                    "function_callable": str(transform_func),
                    "positional_parameter_count": len(positional_params),
                },
            )

        if len(positional_params) <= 1 and not has_var_positional:
            if safe_params:
                logger.warning(
                    "Transformation function '{}' accepts only 'df' but 'params' were provided. "
                    "Params will be ignored.",
                    (
                        transform_func.__name__
                        if hasattr(transform_func, "__name__")
                        else str(transform_func)
                    ),
                )
            return transform_func(input_df, **extra)

        return transform_func(input_df, safe_params, **extra)

    def _get_transform_function(self, function_config: Dict[str, Any]) -> Callable:
        """
        Get transformation from registry.

        If ``function_config["module"]`` is set the module is imported first so
        its ``register_transforms(registry)`` call has a chance to populate the
        local registry before the key lookup.
        """
        transformation_key = function_config.get("key")
        if not transformation_key:
            raise StreamingConfigurationError(
                "Transformation must specify 'key' to reference a registered transformation",
                config_section="function.key",
            )

        # settings.streaming_transform_modules first, then the node's own module: what
        # `ducta stream plan` registers, whoever starts the stream (CLI or a platform).
        module_errors = [
            error
            for error in map(
                self._auto_import_transform_module, configured_transform_modules(self.context)
            )
            if error
        ]
        module_path = function_config.get("module")
        if module_path:
            module_errors.append(self._auto_import_transform_module(str(module_path)) or "")
        module_error = "; ".join(e for e in module_errors if e) or None

        return self._get_registered_transformation(transformation_key, module_error)

    def _auto_import_transform_module(self, module_path: str) -> Optional[str]:
        """Import *module_path* and call register_transforms(registry) if defined.

        ``register_transforms`` runs once per module for this manager; later
        nodes naming the same module reuse what it registered. Returns a message
        when the import or the registration failed, so a lookup that then misses
        can report the real cause instead of only "not registered".
        """
        import importlib
        import os
        import sys

        if module_path in self._registered_transform_modules:
            return None

        cwd = os.getcwd()
        if cwd not in sys.path:
            sys.path.insert(0, cwd)

        try:
            module = importlib.import_module(module_path)
        except Exception as exc:  # noqa: BLE001 — logged: one query's failure must not stop the stream manager
            logger.warning(
                "function.module '{}' could not be imported: {}",
                module_path,
                exc,
            )
            return f"function.module '{module_path}' could not be imported: {exc}"

        fn = getattr(module, "register_transforms", None)
        if callable(fn):
            try:
                fn(self.transformation_registry)
                logger.debug("Auto-registered transforms from module '{}'", module_path)
            except Exception as exc:  # noqa: BLE001 — logged: one query's failure must not stop the stream manager
                logger.warning(
                    "register_transforms() in '{}' raised: {}",
                    module_path,
                    exc,
                )
                return f"register_transforms() in '{module_path}' raised: {exc}"
        self._registered_transform_modules.add(module_path)
        return None

    def _get_registered_transformation(
        self, transformation_key: str, module_error: Optional[str] = None
    ) -> Callable:
        """Get a transformation from this manager's registry."""
        if transformation_key not in self.transformation_registry.list_transformations():
            module_error = (
                register_entry_point(self.transformation_registry, transformation_key)
                or module_error
            )
        try:
            transform_func = self.transformation_registry.get(transformation_key)
        except ValueError as e:
            available = sorted(self.transformation_registry.list_transformations())
            hint = (
                "To register a transform, call "
                "query_manager.transformation_registry.register(key, fn) "
                "before start_pipeline, or expose register_transforms(registry) in the "
                "module named by function.module."
            )
            if module_error:
                hint = f"{module_error}. {hint}"
            available_str = ", ".join(available) if available else "(none)"
            raise StreamingConfigurationError(
                f"Transformation '{transformation_key}' not registered. "
                f"Available transformations: [{available_str}]. {hint}",
                config_section="function.key",
                config_value=transformation_key,
                context={"available_transformations": available, "registration_hint": hint},
            ) from e
        logger.debug(f"Applying transformation: '{transformation_key}'")
        return transform_func

    def _configure_and_start_query(
        self,
        df: DataFrame,
        node_config: Dict[str, Any],
        execution_id: str,
        pipeline_name: str,
    ) -> Tuple[StreamingQuery, str]:
        """Configure and start the streaming query with comprehensive error handling."""
        try:
            output_config = single_spec(node_config, "output")
            if not output_config:
                raise StreamingConfigurationError(
                    "Streaming node must have output configuration",
                    config_section="output",
                )

            # Shallow-copy top level + explicit copies of nested mutable dicts to avoid
            # sharing state across nodes without the overhead of deepcopy.
            # Note: "watermark" is deliberately not copied here — it's resolved
            # and applied earlier in _load_streaming_input (streaming.watermark),
            # not read from this local dict.
            _d = DEFAULT_STREAMING_CONFIG
            streaming_config: Dict[str, Any] = {
                **_d,
                "trigger": dict(_d["trigger"]),
                "options": dict(_d["options"]),
            }
            streaming_config.update(node_config.get("streaming", {}))

            node_name = node_config.get("name", "unknown")
            query_name = (
                streaming_config.get("query_name") or f"{pipeline_name}_{node_name}_{execution_id}"
            )

            # Identifies the node across runs (the query name carries the
            # execution id): the adaptive trigger reads past batch durations here.
            history_key = f"{pipeline_name}::{node_name}"
            if self.progress_sink is not None:
                register = getattr(self.progress_sink, "register_history_key", None)
                if callable(register):
                    register(query_name, history_key)

            checkpoint_location = self._get_checkpoint_location(
                streaming_config.get("checkpoint_location"),
                pipeline_name,
                node_name,
                getattr(df, "sparkSession", None),
            )

            # Validate and reserve checkpoint atomically before Spark operations
            self._validate_and_reserve_checkpoint(checkpoint_location, node_name)

            # From here on the checkpoint is reserved. Any failure before the query
            # is successfully started (invalid trigger, missing format, Spark error)
            # must release the reservation, otherwise the path stays permanently
            # claimed and future retries fail with a misleading "already reserved".
            # On success, ownership transfers to create_and_start_query, which moves
            # the reservation into _active_queries.
            reservation_committed = False
            try:
                output_mode = streaming_config.get("output_mode", StreamingOutputMode.APPEND.value)

                trigger_config = streaming_config.get("trigger", {})
                trigger = self._configure_trigger(trigger_config, query_name, history_key)

                trigger_text = ", ".join(
                    key if value is True else f"{key} {value}"
                    for key, value in (trigger or {}).items()
                )
                logger.debug(
                    f"Configuring streaming query '{query_name}': mode={output_mode}, "
                    f"trigger={trigger_text or 'default'}, checkpoint={checkpoint_location}"
                )

                write_stream = (
                    df.writeStream.outputMode(output_mode)
                    .queryName(query_name)
                    .option("checkpointLocation", checkpoint_location)
                )

                if trigger:
                    write_stream = write_stream.trigger(**trigger)

                output_format = output_config.get("format")
                if not output_format:
                    raise StreamingConfigurationError(
                        "Output configuration must specify format",
                        config_section="output.format",
                    )

                from ducta.stream.micro_batch import (
                    MicroBatchSink,
                    leftover_sink_log,
                    needs_micro_batch,
                    quarantines_malformed,
                    skipped_batches_problem,
                )

                if needs_micro_batch(node_config):
                    stale_log = leftover_sink_log(node_config)
                    if stale_log:
                        raise StreamingConfigurationError(
                            f"Stream node '{node_name}' now writes its file sink batch by "
                            f"batch, but {stale_log} is left from Spark's own sink: Spark "
                            "readers of the folder would skip every new file. Run "
                            f"`ducta stream reset -p {pipeline_name} --node {node_name}` "
                            "(or delete that folder; the data stays)."
                            + (
                                " Or set input.on_malformed: keep to write as before."
                                if quarantines_malformed(node_config)
                                else ""
                            ),
                            config_section="output.path",
                        )
                    # Merge, quarantine or quality: each micro-batch is handled
                    # like a small batch run (see ducta.stream.micro_batch).
                    sink = MicroBatchSink(
                        self.context,
                        node_config,
                        pipeline_name,
                        checkpoint_location,
                        run_id=execution_id,
                        on_batch=lambda stats: self._on_micro_batch(
                            pipeline_name, execution_id, stats
                        ),
                    )

                    def start_query() -> StreamingQuery:
                        return write_stream.foreachBatch(sink).start()

                else:
                    skipped = skipped_batches_problem(
                        node_config,
                        checkpoint_location,
                        pipeline_name,
                        getattr(df, "sparkSession", None),
                    )
                    if skipped:
                        raise StreamingConfigurationError(
                            f"Stream node '{node_name}' {skipped}",
                            config_section="output.path",
                        )
                    writer = self.writer_factory.get_writer(output_format)

                    def start_query() -> StreamingQuery:
                        return writer.write_stream(write_stream, output_config)

                # Serialize the scheduling-conf + .start() window so each query
                # captures its own FAIR pool and shuffle.partitions value.
                with self._query_start_lock:
                    restore_scheduling = self._apply_query_scheduling(
                        df, node_name, streaming_config
                    )
                    try:
                        query = start_query()
                    finally:
                        # The started query keeps its own copy of these settings.
                        restore_scheduling()
                reservation_committed = True
                return query, checkpoint_location
            finally:
                if not reservation_committed:
                    self._release_checkpoint_reservation(checkpoint_location)

        except Exception as e:
            logger.error(f"Error configuring streaming query: {str(e)}")
            if isinstance(e, StreamingError):
                raise
            else:
                raise StreamingQueryError(
                    f"Failed to configure streaming query: {str(e)}",
                    query_name=node_config.get("name", "unknown"),
                    cause=e,
                ) from e

    # ── Delegation to CheckpointManager ─────────────────────────────────────────
    # These thin wrappers keep StreamingQueryManager's internal surface stable
    # (callers and tests use them) while the logic itself lives in
    # ducta.stream.checkpoints.CheckpointManager.

    @staticmethod
    def _is_cloud_path(path: str) -> bool:
        """Check if path is on a cloud filesystem."""
        return CheckpointManager.is_cloud_path(path)

    @staticmethod
    def _sanitize_path_component(component: str) -> str:
        """Sanitize a user-supplied path component to prevent directory traversal."""
        return CheckpointManager.sanitize_path_component(component)

    def _determine_checkpoint_base(self, base_checkpoint: Optional[str]) -> str:
        """Determine the base directory for checkpoints."""
        return self.checkpoint_manager.determine_checkpoint_base(base_checkpoint)

    def _get_checkpoint_location(
        self,
        base_checkpoint: Optional[str],
        pipeline_name: str,
        node_name: str,
        spark: Any = None,
    ) -> str:
        """Get checkpoint location for the streaming query with validation."""
        return self.checkpoint_manager.get_checkpoint_location(
            base_checkpoint, pipeline_name, node_name, spark
        )

    def _validate_and_reserve_checkpoint(self, checkpoint_path: str, node_name: str) -> None:
        """Atomically validate and reserve a checkpoint path to prevent concurrent-start races."""
        self.checkpoint_manager.validate_and_reserve(
            checkpoint_path,
            node_name,
            self._active_queries,
            self._active_queries_lock,
            is_active=self._is_query_active,
        )

    def _release_checkpoint_reservation(self, checkpoint_path: str) -> None:
        """Release a reserved checkpoint when Spark startup fails before query registration."""
        self.checkpoint_manager.release_reservation(checkpoint_path, self._active_queries_lock)

    # ── Delegation to TriggerScheduler ──────────────────────────────────────────

    def _configure_trigger(
        self,
        trigger_config: Dict[str, Any],
        query_name: Optional[str] = None,
        history_key: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Configure streaming trigger with minimum interval validation."""
        return self.trigger_scheduler.configure_trigger(trigger_config, query_name, history_key)

    def _apply_query_scheduling(
        self, df: DataFrame, node_name: str, streaming_config: Dict[str, Any]
    ) -> Callable[[], None]:
        """Pin this query to its own FAIR scheduler pool and tune shuffle partitions.

        Must be called inside ``self._query_start_lock`` and immediately before
        ``.start()`` so the values are captured by *this* query's cloned SQLConf
        and not leaked to / clobbered by concurrent starts. Returns the callable
        that restores the session settings it changed.
        """
        return self.trigger_scheduler.apply_query_scheduling(df, node_name, streaming_config)

    def stop_query(
        self,
        query: StreamingQuery,
        graceful: bool = True,
        timeout_seconds: float = 30.0,
    ) -> bool:
        """
        Stop a streaming query with timeout and error handling.
        """
        try:
            if not self._is_query_active(query):
                logger.info(f"Query '{self._get_query_name(query)}' is already stopped")
                # It no longer owns its checkpoint; keeping the entry would block
                # every later start on the same path.
                self._remove_query_from_active(query)
                return True

            logger.debug(
                f"Stopping streaming query '{self._get_query_name(query)}' (ID: {self._get_query_id(query)})"
            )

            start_time = time.time()
            self._call_stop_or_set_inactive(query)

            if graceful:
                stopped = self._wait_until_stopped(query, start_time, timeout_seconds)
                if not stopped:
                    raise StreamingTimeoutError(
                        f"Query '{self._get_query_name(query)}' did not stop within {timeout_seconds}s. "
                        f"The query may still be running; check Spark UI or call stop again.",
                        context={
                            "query_id": self._get_query_id(query),
                            "query_name": self._get_query_name(query),
                            "timeout_seconds": timeout_seconds,
                        },
                    )

            self._remove_query_from_active(query)

            logger.debug(f"Query '{self._get_query_name(query)}' stopped successfully")
            return True

        except Exception as e:
            logger.error(
                f"Error stopping query '{self._get_query_name(query) or 'unknown'}': {str(e)}"
            )
            raise StreamingQueryError(
                f"Failed to stop query: {str(e)}",
                query_id=self._get_query_id(query),
                query_name=self._get_query_name(query),
                cause=e,
            ) from e

    def _call_stop_or_set_inactive(self, query: StreamingQuery) -> None:
        """
        Invoke the query stop method if available.
        """
        stop_call = getattr(query, "stop", None)
        if callable(stop_call):
            try:
                stop_call()
            except Exception as e:  # noqa: BLE001 — logged: one query's failure must not stop the stream manager
                logger.debug(
                    "Query '{}' stop() raised an exception (may already be stopped): {}",
                    self._get_query_name(query),
                    e,
                )
        else:
            logger.warning(
                "Query '{}' does not expose a callable stop() method — unable to stop it programmatically.",
                self._get_query_name(query),
            )

    def _wait_until_stopped(
        self, query: StreamingQuery, start_time: float, timeout_seconds: float
    ) -> bool:
        """
        Wait until the query becomes inactive or timeout elapses.

        Prefers query.awaitTermination(timeout) when available (Spark native), falling
        back to a polling loop for mock/test objects.
        """
        try:
            remaining = timeout_seconds - (time.time() - start_time)
            if remaining <= 0:
                return not self._is_query_active(query)

            await_fn = getattr(query, "awaitTermination", None)
            if callable(await_fn):
                try:
                    await_fn(remaining)
                    return not self._is_query_active(query)
                except Exception:  # noqa: BLE001 — ignored: one query's failure must not stop the stream manager
                    pass  # fall through to polling

            # Fallback polling (for test mocks that don't implement awaitTermination)
            while self._is_query_active(query) and (time.time() - start_time) < timeout_seconds:
                time.sleep(0.5)
            return not self._is_query_active(query)
        except Exception:  # noqa: BLE001 — falls back: one query's failure must not stop the stream manager
            return False

    def _remove_query_from_active(self, query: StreamingQuery) -> None:
        """
        Remove query entry from the active queries map if present.
        """
        query_key = None
        target_id = self._get_query_id(query)
        with self._active_queries_lock:
            for key, info in self._active_queries.items():
                try:
                    stored = info.get("query")
                    if stored is query:
                        query_key = key
                        break
                    if target_id is not None and self._get_query_id(stored) == target_id:
                        query_key = key
                        break
                except Exception:  # noqa: BLE001 — skipped: one query's failure must not stop the stream manager
                    continue

            if query_key:
                del self._active_queries[query_key]
