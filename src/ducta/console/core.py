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

import os
import re
import stat
import sys
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import List, Optional, Tuple

from loguru import logger  # type: ignore

from ducta.console.ux.log_safety import file_format, private_file_opener, redacting_filter
from ducta.core.errors import DuctaError as EngineError
from ducta.core.errors import ExecutionError as EngineExecutionError

try:
    from ducta.console.ux.rich_logger import RichLoggerManager

    _USE_RICH = True
except ImportError:
    _USE_RICH = False
    logger.debug("Rich not available, using basic logging")


class ConfigFormat(Enum):
    """Supported configuration file formats."""

    YAML = "yaml"
    JSON = "json"
    TOML = "toml"
    DSL = "dsl"  # Domain-specific language format


class LogLevel(Enum):
    """Available logging levels."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class ExitCode(Enum):
    """Standard application exit codes."""

    SUCCESS = 0
    GENERAL_ERROR = 1
    CONFIGURATION_ERROR = 2
    VALIDATION_ERROR = 3
    EXECUTION_ERROR = 4
    DEPENDENCY_ERROR = 5
    SECURITY_ERROR = 6
    #: Another run holds the lock on an output of this pipeline. Nothing ran;
    #: safe to retry later.
    LOCKED = 7
    #: Ctrl+C (128 + SIGINT, the shell's convention): told apart from a failure.
    INTERRUPTED = 130


class DuctaError(EngineError):
    """Base exception for errors raised by the console itself."""

    def __init__(self, message: str, exit_code: ExitCode = ExitCode.GENERAL_ERROR):
        super().__init__(message)
        self.exit_code = exit_code.value if isinstance(exit_code, ExitCode) else int(exit_code)


class ConfigurationError(DuctaError):
    """Raised when configuration is invalid or missing (*hints*: as ValidationError's)."""

    def __init__(self, message: str, hints: Optional[List[Tuple[str, str]]] = None):
        super().__init__(message, ExitCode.CONFIGURATION_ERROR)
        self.hints: List[Tuple[str, str]] = list(hints or [])


class ValidationError(DuctaError):
    """Raised when input validation fails.

    *hints* are ``(label, text)`` lines shown under the message — what exists,
    what to type — e.g. ``("pipelines", "etl, sales")``.
    """

    def __init__(self, message: str, hints: Optional[List[Tuple[str, str]]] = None):
        super().__init__(message, ExitCode.VALIDATION_ERROR)
        self.hints: List[Tuple[str, str]] = list(hints or [])


ExecutionError = EngineExecutionError


class SecurityError(DuctaError):
    """Raised when security validation fails."""

    def __init__(self, message: str):
        super().__init__(message, ExitCode.SECURITY_ERROR)


@dataclass
class CLIConfig:
    """Configuration object for CLI arguments."""

    env: str
    pipeline: str
    node: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    base_path: Optional[Path] = None
    list_pipelines: bool = False
    pipeline_info: Optional[str] = None
    log_level: str = "INFO"
    log_file: Optional[Path] = None
    validate_only: bool = False
    dry_run: bool = False
    sanity_only: bool = False
    verbose: bool = False
    quiet: bool = False
    template: Optional[str] = None
    project_name: Optional[str] = None
    output_path: Optional[Path] = None
    format: str = "yaml"
    no_sample_code: bool = False
    list_templates: bool = False
    model_version: Optional[str] = None
    hyperparams: Optional[str] = None
    sweep: Optional[str] = None
    search: bool = False
    search_metric: Optional[str] = None
    search_trials: Optional[int] = None
    sweep_reuse_upstream: bool = True
    sweep_parallel: int = 1
    max_sweep_size: int = 50
    execution_mode: str = "async"
    reuse_upstream: bool = False
    rerun_all: bool = False
    only: bool = False


VALID_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")


class SecurityValidator:
    """Checks a path before the CLI uses it: inside its base folder, not a system or
    hidden folder, and with safe permissions (looser in permissive mode)."""

    SENSITIVE_DIRS: Tuple[Path, ...]

    if os.name == "posix":
        SENSITIVE_DIRS = (
            Path("/etc"),
            Path("/proc"),
            Path("/sys"),
            Path("/var/run"),
            Path("/root"),
            Path.home() / ".ssh",
        )
    elif os.name == "nt":
        SENSITIVE_DIRS = (
            Path("C:/Windows"),
            Path("C:/Program Files"),
            Path("C:/Program Files (x86)"),
            Path("C:/Users/Administrator"),
        )
    else:
        SENSITIVE_DIRS = ()

    @staticmethod
    def _is_permissive() -> bool:
        val = os.getenv("DUCTA_PERMISSIVE_PATH_VALIDATION", "0")
        return val in ("1", "true", "True", "yes", "YES")

    @staticmethod
    def validate_path(base_path: Path, target_path: Path) -> Path:
        """Ensure target path is within base path boundaries and safe."""
        permissive = SecurityValidator._is_permissive()
        try:
            resolved_base = base_path.resolve()
            resolved_target = target_path.resolve()

            SecurityValidator._check_relative_to_base(resolved_base, resolved_target)
            SecurityValidator._check_sensitive_dirs(resolved_target)
            SecurityValidator._check_hidden_parts(resolved_base, resolved_target)
            SecurityValidator._check_file_permissions(resolved_target, permissive=permissive)

            return resolved_target
        except Exception as e:
            if isinstance(e, SecurityError):
                raise
            raise SecurityError(f"Path validation failed: {e}") from e

    @staticmethod
    def validate_project_root(root: Path) -> Path:
        """The resolved ``root``, once it is known not to be a system folder.

        What ``validate_path(root, root)`` was used for: with the base and the target the
        same, its traversal check could not fail, while its ownership and world-writable
        checks refused any project on a bind mount or a shared volume (``0777``) — even
        with ``DUCTA_PERMISSIVE_PATH_VALIDATION``. A project root is where the user is
        working, so only the system folders are refused.
        """
        try:
            resolved = root.resolve()
        except OSError as e:
            raise SecurityError(f"Path validation failed: {e}") from e
        SecurityValidator._check_sensitive_dirs(resolved)
        return resolved

    @staticmethod
    def _check_relative_to_base(resolved_base: Path, resolved_target: Path) -> None:
        """Check if target is within base path."""
        try:
            resolved_target.relative_to(resolved_base)
        except ValueError as exc:
            raise SecurityError(f"Path traversal attempt blocked: {resolved_target}") from exc

    @staticmethod
    def _check_sensitive_dirs(resolved_target: Path) -> None:
        for sensitive_dir in SecurityValidator.SENSITIVE_DIRS:
            # The target is resolved, so the folder must be too: `/etc` is `/private/etc`
            # on macOS, and the unresolved name never matched.
            for candidate in {sensitive_dir, sensitive_dir.resolve()}:
                try:
                    resolved_target.relative_to(candidate)
                except ValueError:
                    continue
                raise SecurityError(f"Access to sensitive directory '{sensitive_dir}' denied")

    @staticmethod
    def _check_hidden_parts(resolved_base: Path, resolved_target: Path) -> None:
        """Reject paths whose *target-relative-to-base* components are hidden."""
        relative_parts = resolved_target.relative_to(resolved_base).parts
        for part in relative_parts:
            if part.startswith(".") and part not in (".", ".."):
                raise SecurityError(f"Access to hidden path denied: {resolved_target}")

    @staticmethod
    def _check_file_permissions(resolved_target: Path, permissive: bool = False) -> None:
        """Check file permissions and ownership.

        In permissive mode ownership and some permission checks are skipped.
        """
        if not resolved_target.exists():
            return
        try:
            stat_info = os.stat(resolved_target)
            if os.name == "posix":
                SecurityValidator._check_posix_permissions(resolved_target, stat_info, permissive)
        except OSError:
            pass

    @staticmethod
    def _check_posix_permissions(
        resolved_target: Path, stat_info: os.stat_result, permissive: bool = False
    ) -> None:
        """Check POSIX-specific file permissions and ownership."""
        if hasattr(stat, "S_IWOTH") and (stat_info.st_mode & stat.S_IWOTH):
            raise SecurityError(f"World-writable file detected: {resolved_target}")
        if not permissive and hasattr(os, "getuid") and stat_info.st_uid != os.getuid():
            raise SecurityError(f"File not owned by current user: {resolved_target}")


class LoggerManager:
    """Sets up the CLI's logging: console verbosity and the optional log file."""

    @staticmethod
    def setup(
        level: str = "INFO",
        log_file: Optional[str] = None,
        verbose: bool = False,
        quiet: bool = False,
        file_logging: bool = True,
        compact: bool = False,
    ) -> None:
        """Configure console logging, and a file sink unless *file_logging* is off.

        *compact* is the CLI's default view (``ducta.console.ux.view``).

        Both branches default the file sink to a project-relative path, so it has
        to be suppressible for commands that run outside a project — see the note
        in `RichLoggerManager.setup`. An explicit *log_file* always wins.
        """
        if _USE_RICH:
            RichLoggerManager.setup(
                level=level,
                log_file=log_file,
                verbose=verbose,
                quiet=quiet,
                show_time=True,
                show_path=verbose,
                enable_rich_tracebacks=not compact,
                file_logging=file_logging,
                compact=compact,
            )
        else:
            logger.remove()
            console_level = "ERROR" if quiet else ("DEBUG" if verbose else level.upper())
            logger.add(
                sys.stderr,
                format="{time:HH:mm:ss} | {level: <8} | {message}",
                colorize=True,
                level=console_level,
            )
            if not file_logging and not log_file:
                return
            log_path = Path(log_file) if log_file else Path("logs/ducta.log")
            log_path.parent.mkdir(parents=True, exist_ok=True)
            logger.add(
                log_path,
                format=file_format("{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {message}"),
                rotation="10 MB",
                retention="7 days",
                level="DEBUG",
                filter=redacting_filter,
                opener=private_file_opener,
            )


class PathManager:
    def __init__(self, config_dir: Optional[Path] = None):
        self.config_dir = config_dir
        self.added_paths: List[str] = []
        self.original_cwd = Path.cwd()

    def setup_import_paths(self) -> None:
        if not self.config_dir:
            return
        try:
            validated_dir = SecurityValidator.validate_path(self.original_cwd, self.config_dir)
            for path in [
                validated_dir,
                validated_dir / "src",
                validated_dir / "lib",
                validated_dir.parent,
                validated_dir.parent / "src",
            ]:
                if path.exists() and path.is_dir():
                    self._add_to_path(str(path))
        except SecurityError as e:
            logger.error("Security violation in path setup: {}", e)

    def _add_to_path(self, path_str: str) -> None:
        if path_str not in sys.path:
            sys.path.insert(0, path_str)
            self.added_paths.append(path_str)

    def cleanup(self) -> None:
        for path in self.added_paths:
            while path in sys.path:
                sys.path.remove(path)
        self.added_paths.clear()

    def __enter__(self) -> "PathManager":
        self.setup_import_paths()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.cleanup()


def parse_iso_date(date_str: Optional[str]) -> Optional[str]:
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as e:
        raise ValidationError(f"Invalid date format '{date_str}'. Use YYYY-MM-DD") from e


def validate_date_range(start_date: Optional[str], end_date: Optional[str]) -> None:
    if start_date and end_date:
        try:
            sd = datetime.strptime(start_date, "%Y-%m-%d")
            ed = datetime.strptime(end_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValidationError("Dates must be in YYYY-MM-DD format") from exc
        if sd > ed:
            raise ValidationError(f"Start date {start_date} must be <= end date {end_date}")
