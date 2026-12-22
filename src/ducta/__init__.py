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

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any

from loguru import logger

try:
    __version__ = version("ducta")
except PackageNotFoundError:  # pragma: no cover - not installed (e.g. running from source)
    __version__ = "0.0.0+unknown"

# Silence the library by default (standard loguru pattern for libraries).
# Ducta emits no log records unless the consuming application explicitly turns
# them on with ``logger.enable("ducta")``. The CLI and API server do this when
# they configure their own handlers. This guarantees Ducta's internal module
# paths (its core) are never exposed to end users through stray import-time logs.
logger.disable("ducta")


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────
#
# The names below are the supported surface: what Ducta promises not to move
# without a deprecation. Everything else — `ducta.core.executors.batch`,
# `ducta.check.engine`, the ~400 names the submodules export — is internal, and
# importing from those paths couples you to a layout that is still moving.
#
# This matters now because "declare the public Python API stable" is the gate to
# leaving alpha. Without a façade, declaring stability would have meant freezing
# every internal module path anyone happened to import from.
#
# Resolved lazily through PEP 562's module `__getattr__`. Importing these eagerly
# would pull `ducta.core` (and transitively pyspark, mlflow, pydantic…) into
# every `import ducta`, and a bare `pip install ducta` deliberately supports
# `ducta init`, `ducta config` and `ducta certify` with none of those
# installed. `import ducta` stays cheap; `ducta.PipelineExecutor` pays for what
# it touches, and raises the underlying ImportError naming the missing extra.

_PUBLIC_API: dict[str, str] = {
    # Execution
    "PipelineExecutor": "ducta.core.executors",
    # What an ML node receives as `ml_context` (docs/mlops.rst types its nodes with it)
    "MLNodeContext": "ducta.core.ml_context",
    # Configuration
    "Context": "ducta.setting.contexts",
    "load_project": "ducta.setting.project.loader",
    # A catalog dataset from a notebook, read as a node reads it
    "read_dataset": "ducta.gate.notebook",
    # Engine: which one a project can run on (pandas, no JVM, or Spark), and choosing it
    "LandError": "ducta.gate.gateway.source_errors",
    "FileNotReadable": "ducta.gate.gateway.source_errors",
    "SourceUnreachable": "ducta.gate.gateway.source_errors",
    # Declarative stages: a node's steps instead of Python, on Spark or pandas
    "compile_stages": "ducta.core.stages.compile",
    "validate_stages": "ducta.core.stages.compile",
    "STAGE_OPERATIONS": "ducta.core.stages.compile",
    "run_stages": "ducta.core.stages.runtime",
    "StageError": "ducta.core.stages.errors",
    # Where Ducta never connects: cloud metadata services (and private networks on demand)
    "safe_address": "ducta.gate.gateway.netguard",
    "is_metadata_host": "ducta.gate.gateway.netguard",
    "UnsafeHost": "ducta.gate.gateway.netguard",
    # Run certificates
    "RunCertificate": "ducta.core.certificate",
    "build_certificate": "ducta.core.certificate",
    "load_certificate": "ducta.core.certificate",
    "verify_certificate": "ducta.core.certificate",
    # A person's certification of a run, signed, next to its certificate
    "generate_ed25519_pair": "ducta.core.signing",
    # Data quality — `register_check` is the documented extension point
    "register_check": "ducta.check",
    "CheckResult": "ducta.check",
    "QualityReport": "ducta.check",
    # Profiling: what a dataset contains (docs/quality.rst, "Profiling a dataset")
    "profile_dataset": "ducta.check.profiling",
    "DatasetProfile": "ducta.check.profiling",
    "ColumnProfile": "ducta.check.profiling",
    # I/O extension points
    "ReaderFactory": "ducta.gate",
    "WriterFactory": "ducta.gate",
    "register_reader": "ducta.gate",
    "register_writer": "ducta.gate",
    # Errors, so `except ducta.DuctaError` works without knowing the layout
    "DuctaError": "ducta.core.errors",
    "ChainExecutionError": "ducta.core.errors",
    "ConfigurationError": "ducta.core.errors",
    "DataError": "ducta.core.errors",
    "DependencyCycleError": "ducta.core.errors",
    "ExecutionError": "ducta.core.errors",
    "MLOpsRequiredError": "ducta.core.errors",
    "NodeExecutionError": "ducta.core.errors",
    "NodeNotFoundError": "ducta.core.errors",
    "NodeTimeoutError": "ducta.core.errors",
    "PipelineExecutionError": "ducta.core.errors",
    "PipelineNotFoundError": "ducta.core.errors",
    "PreflightError": "ducta.core.errors",
    "SanityCheckFailedError": "ducta.core.errors",
    "SchemaValidationError": "ducta.core.errors",
    # ── For platforms built on Ducta (ducta-server): the engine as they drive it ──
    # Projects: files, settings, environments, problems
    "apply_environment": "ducta.setting.project.loader",
    "canonical": "ducta.setting.project.decompile",
    "CATALOG_DIR": "ducta.setting.project.loader",
    "catalog_dir_files": "ducta.setting.project.loader",
    "CATALOG_FILE": "ducta.setting.project.loader",
    "catalog_location": "ducta.setting.project.loader",
    "ChecksBlock": "ducta.setting.project.schema",
    "compile_checks": "ducta.setting.project.loader",
    "compile_project": "ducta.setting.project.loader",
    "dataset_producers": "ducta.setting.project.decompile",
    "decompile": "ducta.setting.project.decompile",
    "decompile_node": "ducta.setting.project.decompile",
    "DEFAULT_ENVIRONMENTS": "ducta.setting.environments",
    "effective_node_config": "ducta.setting.node_effective_config",
    "find_nearest_project": "ducta.setting.project.context",
    "find_project_root": "ducta.setting.project.loader",
    "first_difference": "ducta.setting.project.decompile",
    "get_base_environment": "ducta.setting.environments",
    "governance_problems": "ducta.setting.governance",
    "INTENTS_DIR": "ducta.setting.project.reader",
    "json_schema": "ducta.setting.project.schema",
    "load_project_context": "ducta.setting.project.context",
    "load_project_v2": "ducta.setting.project.loader",
    "merge_pipeline_depends_on": "ducta.setting.dependency_inference",
    "ml_plan": "ducta.setting.project.inspect",
    "ModelRef": "ducta.setting.project.schema",
    "NODE_TEMPLATES_DIR": "ducta.setting.project.defaults",
    "normalize_environment": "ducta.setting.environments",
    "other_format": "ducta.setting.project.reader",
    "override_diff": "ducta.setting.project.decompile",
    "parse_problems": "ducta.setting.problems",
    "PIPELINE_TEMPLATES_DIR": "ducta.setting.project.defaults",
    "PipelineDependencyResolver": "ducta.setting.pipeline_dependency_resolver",
    "PipelineFile": "ducta.setting.project.schema",
    "PIPELINES_DIR": "ducta.setting.project.loader",
    "Project": "ducta.setting.project.loader",
    "PROJECT_FILE": "ducta.setting.project.reader",
    "project_file": "ducta.setting.project.loader",
    "ProjectConfigError": "ducta.setting.project.loader",
    "QUALITY_DIR": "ducta.setting.project.reader",
    "QUALITY_FILE_KEYS": "ducta.setting.project.reader",
    "quality_files": "ducta.setting.project.reader",
    "QUALITY_PIPELINES_DIR": "ducta.setting.project.reader",
    "quality_problems": "ducta.setting.project.quality_advice",
    "read_project": "ducta.setting.project.loader",
    "template_param_values": "ducta.setting.project.defaults",
    "TransformNode": "ducta.setting.project.schema",
    "UNCHANGED": "ducta.setting.project.decompile",
    "validate_project": "ducta.setting.project.loader",
    "visible_in": "ducta.setting.project.loader",
    "wiring_problems": "ducta.setting.project.wiring",
    # Running a project and seeing it run
    "CoreSettings": "ducta.core.settings",
    "execution_id_var": "ducta.core.execution_context",
    "expand_sweep": "ducta.core.sweep",
    "get_context_value": "ducta.core.context_utils",
    "get_reporter": "ducta.reporting",
    "get_storage_backend": "ducta.core.storage",
    "new_sweep_id": "ducta.core.sweep",
    "node_id_var": "ducta.core.execution_context",
    "NODE_STATUS_RE": "ducta.core.execution.node_status",
    "NodeCommand": "ducta.core.commands",
    "pin_served_models": "ducta.core.scratch",
    "prepare_reproduction": "ducta.core.scratch",
    "redirect_writes": "ducta.core.scratch",
    "reproduction_window": "ducta.core.scratch",
    "RETRAIN_ATTR": "ducta.core.ledger",
    "RUN_ID_ATTR": "ducta.core.ledger",
    "run_on_pandas": "ducta.core.stages.runtime",
    "SecureModuleImporter": "ducta.core.import_security",
    "set_reporter": "ducta.reporting",
    "SweepError": "ducta.core.sweep",
    "validate_all_pipelines": "ducta.core.preflight",
    "validate_pipeline": "ducta.core.preflight",
    # Run certificates: where they are, signing, verifying
    "candidate_runs_dirs": "ducta.core.certificate",
    "certificate_dir": "ducta.core.certificate",
    "diff_certificates": "ducta.core.certificate",
    "ED25519_PREFIX": "ducta.core.signing",
    "find_certificate_dir": "ducta.core.certificate",
    "iter_certificate_dirs": "ducta.core.certificate",
    "resolve_signing_key_from_dir": "ducta.core.certificate",
    "search_environments": "ducta.core.certificate",
    "sign_certificate_file": "ducta.core.certificate",
    "SIGNER_ENV": "ducta.core.certificate",
    "TO_SIGN_ATTR": "ducta.core.certificate",
    "verify_certificate_data": "ducta.core.certificate",
    # Quality phases and checks
    "COMMON_CHECK_PARAMS": "ducta.check.core",
    "DFAdapter": "ducta.check.core",
    "execute_check": "ducta.check.engine",
    "infer_spec": "ducta.check.profiling",
    "QUALITY_CHECKS_REGISTRY": "ducta.check.core",
    "QualityChecksFailed": "ducta.check.core",
    "QualityReporter": "ducta.check.engine",
    "QualityService": "ducta.check.service",
    "SanityPhaseRunner": "ducta.check.engine",
    "ValidationPhaseRunner": "ducta.check",
    # Data in and out: readers, inputs, connectors, the network guard
    "check_host": "ducta.gate.gateway.netguard",
    "check_spec": "ducta.gate.gateway.database",
    "ConnectionSpec": "ducta.setting.connections",
    "Connector": "ducta.gate.gateway.database",
    "DatabaseSpec": "ducta.gate.gateway.database",
    "ENGINES": "ducta.gate.factories",
    "IngestionService": "ducta.setting.connections",
    "IngestionServiceError": "ducta.setting.connections",
    "InputLoader": "ducta.gate.input",
    "IOManagerError": "ducta.gate.exceptions",
    "PandasExcelReader": "ducta.gate.pandas_io",
    "read_dotenv": "ducta.gate.gateway.credentials",
    "READERS": "ducta.gate.pandas_io",
    "validate_predicate": "ducta.gate.sql",
    # Models: tracking, registry, serving
    "DEFAULT_REGISTRY_PATH": "ducta.mlrun.config",
    "DEFAULT_TRACKING_PATH": "ducta.mlrun.config",
    "ExperimentTracker": "ducta.mlrun.experiment_tracking",
    "LocalStorageBackend": "ducta.mlrun.storage",
    "MLOpsConfig": "ducta.mlrun.config",
    "ModelGarbageCollector": "ducta.mlrun.gc",
    "ModelRegistry": "ducta.mlrun.model_registry",
    "ModelStage": "ducta.mlrun.model_registry",
    "pinned_versions": "ducta.mlrun.gc",
    "PromotionPolicy": "ducta.mlrun.model_registry",
    "resolve_model": "ducta.mlrun.serving",
    "run_summary": "ducta.mlrun.summary",
    "ServingError": "ducta.mlrun.serving",
    "StorageBackendFactory": "ducta.mlrun.config",
    # Streams: journal, node state, plan
    "derive_node_state": "ducta.stream.node_state",
    "find_run": "ducta.stream.journal",
    "finite_number": "ducta.stream.node_state",
    "journal_base": "ducta.stream.journal",
    "node_names": "ducta.stream.node_state",
    "PipelineType": "ducta.stream.constants",
    "plan_pipeline": "ducta.stream.plan",
    "summarize": "ducta.stream.journal",
    # Console: exit codes, loggers, reporters, templates
    "ConsoleReporter": "ducta.console.ux.reporter",
    "ExitCode": "ducta.console.core",
    "LoggerManager": "ducta.console.core",
    "print_execution_header": "ducta.console.ux.rich_logger",
    "print_process_separator": "ducta.console.ux.rich_logger",
    "RichLoggerManager": "ducta.console.ux.rich_logger",
    "SecurityValidator": "ducta.console.core",
    "TemplateCommand": "ducta.console.template",
    "TemplateFactory": "ducta.console.templates",
    "TemplateGenerator": "ducta.console.templates",
    "TemplateType": "ducta.console.templates",
    # Utilities: atomic writes, locks, redaction, state folders
    "atomic_write_bytes": "ducta.fsio",
    "atomic_write_json": "ducta.fsio",
    "atomic_write_text": "ducta.fsio",
    "find_secrets": "ducta.redaction",
    "redact": "ducta.redaction",
    "redact_code": "ducta.redaction",
    "redact_config": "ducta.redaction",
    "redact_text": "ducta.redaction",
    "try_lock_fd": "ducta.locking",
    "unlock_fd": "ducta.locking",
    # Engine rules a platform calls instead of keeping a copy of them
    "function_source_hash": "ducta.core.code_fingerprint",
    "resolve_node_dependencies": "ducta.setting.dependency_inference",
    "canonical_hash": "ducta.core.signing",
    "sign_digest": "ducta.core.signing",
    "verify_digest": "ducta.core.signing",
    "dataset_location": "ducta.gate.output.paths",
    "resolved_tree": "ducta.setting.project.inspect",
    "absolute_paths": "ducta.setting.project.context",
    "project_graph": "ducta.setting.project.graph",
    "dependency_notes": "ducta.setting.project.wiring",
    "node_reads": "ducta.setting.project.validation",
    "node_writes": "ducta.setting.project.validation",
}


#: Public names that are a module, or that differ from the name where they live (the
#: name there says too little at the top level: `files`, `errors`, `RunStatus`, …).
#: Public name → (module, attribute; None for the module itself).
_PUBLIC_ALIASES: dict[str, tuple[str, str | None]] = {
    "project_files": ("ducta.setting.project.files", None),
    "load_project_file": ("ducta.setting.project.files", "load"),
    "load_project_yaml": ("ducta.setting.project.files", "load_yaml"),
    "ConfigProblem": ("ducta.setting.problems", "Problem"),
    "detect_stack": ("ducta.runtime_check", "detect"),
    "reserve_env": ("ducta.reserved_env", "reserve"),
    "stack_problems": ("ducta.runtime_check", "problems"),
    "mlops_exceptions": ("ducta.mlrun.exceptions", None),
    "ExperimentRunStatus": ("ducta.mlrun.experiment_tracking", "RunStatus"),
    "ModelValidationError": ("ducta.mlrun.validators", "ValidationError"),
    "engine_errors": ("ducta.core.errors", None),
    "state": ("ducta.state", None),
}

if TYPE_CHECKING:  # pragma: no cover - for type checkers and IDE completion
    from ducta import state
    from ducta.check import CheckResult, QualityReport, ValidationPhaseRunner, register_check
    from ducta.check.core import (
        COMMON_CHECK_PARAMS,
        QUALITY_CHECKS_REGISTRY,
        DFAdapter,
        QualityChecksFailed,
    )
    from ducta.check.engine import QualityReporter, SanityPhaseRunner, execute_check
    from ducta.check.profiling import ColumnProfile, DatasetProfile, infer_spec, profile_dataset
    from ducta.check.service import QualityService
    from ducta.console.core import ExitCode, LoggerManager, SecurityValidator
    from ducta.console.template import TemplateCommand
    from ducta.console.templates import TemplateFactory, TemplateGenerator, TemplateType
    from ducta.console.ux.reporter import ConsoleReporter
    from ducta.console.ux.rich_logger import (
        RichLoggerManager,
        print_execution_header,
        print_process_separator,
    )
    from ducta.core import errors as engine_errors
    from ducta.core.certificate import (
        SIGNER_ENV,
        TO_SIGN_ATTR,
        RunCertificate,
        build_certificate,
        candidate_runs_dirs,
        certificate_dir,
        diff_certificates,
        find_certificate_dir,
        iter_certificate_dirs,
        load_certificate,
        resolve_signing_key_from_dir,
        search_environments,
        sign_certificate_file,
        verify_certificate,
        verify_certificate_data,
    )
    from ducta.core.code_fingerprint import function_source_hash
    from ducta.core.commands import NodeCommand
    from ducta.core.context_utils import get_context_value
    from ducta.core.errors import (
        ChainExecutionError,
        ConfigurationError,
        DataError,
        DependencyCycleError,
        DuctaError,
        ExecutionError,
        MLOpsRequiredError,
        NodeExecutionError,
        NodeNotFoundError,
        NodeTimeoutError,
        PipelineExecutionError,
        PipelineNotFoundError,
        PreflightError,
        SanityCheckFailedError,
        SchemaValidationError,
    )
    from ducta.core.execution.node_status import NODE_STATUS_RE
    from ducta.core.execution_context import execution_id_var, node_id_var
    from ducta.core.executors import PipelineExecutor
    from ducta.core.import_security import SecureModuleImporter
    from ducta.core.ledger import RETRAIN_ATTR, RUN_ID_ATTR
    from ducta.core.ml_context import MLNodeContext
    from ducta.core.preflight import validate_all_pipelines, validate_pipeline
    from ducta.core.scratch import (
        pin_served_models,
        prepare_reproduction,
        redirect_writes,
        reproduction_window,
    )
    from ducta.core.settings import CoreSettings
    from ducta.core.signing import (
        ED25519_PREFIX,
        canonical_hash,
        generate_ed25519_pair,
        sign_digest,
        verify_digest,
    )
    from ducta.core.stages.compile import STAGE_OPERATIONS, compile_stages, validate_stages
    from ducta.core.stages.errors import StageError
    from ducta.core.stages.runtime import run_on_pandas, run_stages
    from ducta.core.storage import get_storage_backend
    from ducta.core.sweep import SweepError, expand_sweep, new_sweep_id
    from ducta.fsio import atomic_write_bytes, atomic_write_json, atomic_write_text
    from ducta.gate import ReaderFactory, WriterFactory
    from ducta.gate.exceptions import IOManagerError
    from ducta.gate.factories import ENGINES
    from ducta.gate.gateway.credentials import read_dotenv
    from ducta.gate.gateway.database import Connector, DatabaseSpec, check_spec
    from ducta.gate.gateway.netguard import UnsafeHost, check_host, is_metadata_host, safe_address
    from ducta.gate.gateway.source_errors import FileNotReadable, LandError, SourceUnreachable
    from ducta.gate.input import InputLoader
    from ducta.gate.notebook import read_dataset
    from ducta.gate.output.paths import dataset_location
    from ducta.gate.pandas_io import READERS, PandasExcelReader
    from ducta.gate.sql import validate_predicate
    from ducta.locking import try_lock_fd, unlock_fd
    from ducta.mlrun import exceptions as mlops_exceptions
    from ducta.mlrun.config import (
        DEFAULT_REGISTRY_PATH,
        DEFAULT_TRACKING_PATH,
        MLOpsConfig,
        StorageBackendFactory,
    )
    from ducta.mlrun.experiment_tracking import ExperimentTracker
    from ducta.mlrun.experiment_tracking import RunStatus as ExperimentRunStatus
    from ducta.mlrun.gc import ModelGarbageCollector, pinned_versions
    from ducta.mlrun.model_registry import ModelRegistry, ModelStage, PromotionPolicy
    from ducta.mlrun.serving import ServingError, resolve_model
    from ducta.mlrun.storage import LocalStorageBackend
    from ducta.mlrun.summary import run_summary
    from ducta.mlrun.validators import ValidationError as ModelValidationError
    from ducta.redaction import find_secrets, redact, redact_code, redact_config, redact_text
    from ducta.reporting import get_reporter, set_reporter
    from ducta.reserved_env import reserve as reserve_env
    from ducta.runtime_check import detect as detect_stack
    from ducta.runtime_check import problems as stack_problems
    from ducta.setting.connections import ConnectionSpec, IngestionService, IngestionServiceError
    from ducta.setting.contexts import Context
    from ducta.setting.dependency_inference import (
        merge_pipeline_depends_on,
        resolve_node_dependencies,
    )
    from ducta.setting.environments import (
        DEFAULT_ENVIRONMENTS,
        get_base_environment,
        normalize_environment,
    )
    from ducta.setting.governance import governance_problems
    from ducta.setting.node_effective_config import effective_node_config
    from ducta.setting.pipeline_dependency_resolver import PipelineDependencyResolver
    from ducta.setting.problems import Problem as ConfigProblem
    from ducta.setting.problems import parse_problems
    from ducta.setting.project import files as project_files
    from ducta.setting.project.context import (
        absolute_paths,
        find_nearest_project,
        load_project_context,
    )
    from ducta.setting.project.decompile import (
        UNCHANGED,
        canonical,
        dataset_producers,
        decompile,
        decompile_node,
        first_difference,
        override_diff,
    )
    from ducta.setting.project.defaults import (
        NODE_TEMPLATES_DIR,
        PIPELINE_TEMPLATES_DIR,
        template_param_values,
    )
    from ducta.setting.project.files import load as load_project_file
    from ducta.setting.project.files import load_yaml as load_project_yaml
    from ducta.setting.project.graph import project_graph
    from ducta.setting.project.inspect import ml_plan, resolved_tree
    from ducta.setting.project.loader import (
        CATALOG_DIR,
        CATALOG_FILE,
        PIPELINES_DIR,
        Project,
        ProjectConfigError,
        apply_environment,
        catalog_dir_files,
        catalog_location,
        compile_checks,
        compile_project,
        find_project_root,
        load_project,
        load_project_v2,
        project_file,
        read_project,
        validate_project,
        visible_in,
    )
    from ducta.setting.project.quality_advice import quality_problems
    from ducta.setting.project.reader import (
        INTENTS_DIR,
        PROJECT_FILE,
        QUALITY_DIR,
        QUALITY_FILE_KEYS,
        QUALITY_PIPELINES_DIR,
        other_format,
        quality_files,
    )
    from ducta.setting.project.schema import (
        ChecksBlock,
        ModelRef,
        PipelineFile,
        TransformNode,
        json_schema,
    )
    from ducta.setting.project.validation import node_reads, node_writes
    from ducta.setting.project.wiring import dependency_notes, wiring_problems
    from ducta.stream.constants import PipelineType
    from ducta.stream.journal import find_run, journal_base, summarize
    from ducta.stream.node_state import derive_node_state, finite_number, node_names
    from ducta.stream.plan import plan_pipeline


def __getattr__(name: str) -> Any:
    """Resolve a public name on first access (PEP 562)."""
    import importlib

    module_path = _PUBLIC_API.get(name)
    if module_path is not None:
        return getattr(importlib.import_module(module_path), name)
    if name in _PUBLIC_ALIASES:
        module_path, attr = _PUBLIC_ALIASES[name]
        module = importlib.import_module(module_path)
        return module if attr is None else getattr(module, attr)
    raise AttributeError(f"module 'ducta' has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)


# Spelled out rather than derived from `_PUBLIC_API` and `_PUBLIC_ALIASES`, so that linters, IDEs and
# `from ducta import *` see the surface statically. `test_public_api.py` asserts
# the two stay in step.
__all__ = [
    "__version__",
    # Execution
    "PipelineExecutor",
    "MLNodeContext",
    # Configuration
    "Context",
    "load_project",
    "read_dataset",
    # Engine
    "compile_stages",
    "validate_stages",
    "STAGE_OPERATIONS",
    "run_stages",
    "StageError",
    "LandError",
    "FileNotReadable",
    "SourceUnreachable",
    "safe_address",
    "is_metadata_host",
    "UnsafeHost",
    # Run certificates
    "RunCertificate",
    "build_certificate",
    "load_certificate",
    "verify_certificate",
    "generate_ed25519_pair",
    # Data quality
    "register_check",
    "CheckResult",
    "QualityReport",
    # Profiling
    "profile_dataset",
    "DatasetProfile",
    "ColumnProfile",
    # I/O extension points
    "ReaderFactory",
    "WriterFactory",
    "register_reader",
    "register_writer",
    # Errors
    "DuctaError",
    "ChainExecutionError",
    "ConfigurationError",
    "DataError",
    "DependencyCycleError",
    "ExecutionError",
    "MLOpsRequiredError",
    "NodeExecutionError",
    "NodeNotFoundError",
    "NodeTimeoutError",
    "PipelineExecutionError",
    "PipelineNotFoundError",
    "PreflightError",
    "SanityCheckFailedError",
    "SchemaValidationError",
    # ── For platforms built on Ducta (ducta-server) ──
    # Projects: files, settings, environments, problems
    "apply_environment",
    "canonical",
    "CATALOG_DIR",
    "catalog_dir_files",
    "CATALOG_FILE",
    "catalog_location",
    "ChecksBlock",
    "compile_checks",
    "compile_project",
    "ConfigProblem",
    "dataset_producers",
    "decompile",
    "decompile_node",
    "DEFAULT_ENVIRONMENTS",
    "effective_node_config",
    "find_nearest_project",
    "find_project_root",
    "first_difference",
    "get_base_environment",
    "governance_problems",
    "INTENTS_DIR",
    "json_schema",
    "load_project_context",
    "load_project_file",
    "load_project_v2",
    "load_project_yaml",
    "merge_pipeline_depends_on",
    "ml_plan",
    "ModelRef",
    "NODE_TEMPLATES_DIR",
    "normalize_environment",
    "other_format",
    "override_diff",
    "parse_problems",
    "PIPELINE_TEMPLATES_DIR",
    "PipelineDependencyResolver",
    "PipelineFile",
    "PIPELINES_DIR",
    "Project",
    "PROJECT_FILE",
    "project_file",
    "project_files",
    "ProjectConfigError",
    "QUALITY_DIR",
    "QUALITY_FILE_KEYS",
    "quality_files",
    "QUALITY_PIPELINES_DIR",
    "quality_problems",
    "read_project",
    "template_param_values",
    "TransformNode",
    "UNCHANGED",
    "validate_project",
    "visible_in",
    "wiring_problems",
    # Running a project and seeing it run
    "CoreSettings",
    "detect_stack",
    "execution_id_var",
    "expand_sweep",
    "get_context_value",
    "get_reporter",
    "get_storage_backend",
    "new_sweep_id",
    "node_id_var",
    "NODE_STATUS_RE",
    "NodeCommand",
    "pin_served_models",
    "prepare_reproduction",
    "redirect_writes",
    "reproduction_window",
    "reserve_env",
    "RETRAIN_ATTR",
    "RUN_ID_ATTR",
    "run_on_pandas",
    "SecureModuleImporter",
    "set_reporter",
    "stack_problems",
    "SweepError",
    "validate_all_pipelines",
    "validate_pipeline",
    # Run certificates: where they are, signing, verifying
    "candidate_runs_dirs",
    "certificate_dir",
    "diff_certificates",
    "ED25519_PREFIX",
    "find_certificate_dir",
    "iter_certificate_dirs",
    "resolve_signing_key_from_dir",
    "search_environments",
    "sign_certificate_file",
    "SIGNER_ENV",
    "TO_SIGN_ATTR",
    "verify_certificate_data",
    # Quality phases and checks
    "COMMON_CHECK_PARAMS",
    "DFAdapter",
    "execute_check",
    "infer_spec",
    "QUALITY_CHECKS_REGISTRY",
    "QualityChecksFailed",
    "QualityReporter",
    "QualityService",
    "SanityPhaseRunner",
    "ValidationPhaseRunner",
    # Data in and out: readers, inputs, connectors, the network guard
    "check_host",
    "check_spec",
    "ConnectionSpec",
    "Connector",
    "DatabaseSpec",
    "ENGINES",
    "IngestionService",
    "IngestionServiceError",
    "InputLoader",
    "IOManagerError",
    "PandasExcelReader",
    "read_dotenv",
    "READERS",
    "validate_predicate",
    # Models: tracking, registry, serving
    "DEFAULT_REGISTRY_PATH",
    "DEFAULT_TRACKING_PATH",
    "ExperimentRunStatus",
    "ExperimentTracker",
    "LocalStorageBackend",
    "mlops_exceptions",
    "MLOpsConfig",
    "ModelGarbageCollector",
    "ModelRegistry",
    "ModelStage",
    "ModelValidationError",
    "pinned_versions",
    "PromotionPolicy",
    "resolve_model",
    "run_summary",
    "ServingError",
    "StorageBackendFactory",
    # Streams: journal, node state, plan
    "derive_node_state",
    "find_run",
    "finite_number",
    "journal_base",
    "node_names",
    "PipelineType",
    "plan_pipeline",
    "summarize",
    # Console: exit codes, loggers, reporters, templates
    "ConsoleReporter",
    "ExitCode",
    "LoggerManager",
    "print_execution_header",
    "print_process_separator",
    "RichLoggerManager",
    "SecurityValidator",
    "TemplateCommand",
    "TemplateFactory",
    "TemplateGenerator",
    "TemplateType",
    # Utilities: atomic writes, locks, redaction, state folders
    "atomic_write_bytes",
    "atomic_write_json",
    "atomic_write_text",
    "engine_errors",
    "find_secrets",
    "redact",
    "redact_code",
    "redact_config",
    "redact_text",
    "state",
    "try_lock_fd",
    "unlock_fd",
    # ── Engine rules a platform calls instead of keeping a copy of them ──
    "function_source_hash",
    "resolve_node_dependencies",
    "canonical_hash",
    "sign_digest",
    "verify_digest",
    "dataset_location",
    "resolved_tree",
    "absolute_paths",
    "project_graph",
    "dependency_notes",
    "node_reads",
    "node_writes",
]
