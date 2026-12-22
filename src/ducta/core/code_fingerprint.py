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

import ast
import hashlib
import inspect
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from loguru import logger  # type: ignore

ALGO_SOURCE = "source-sha256/v1"
_HASH_PREFIX = "sha256:"
SCOPE_FUNCTION = "function"
SCOPE_MODULE = "module"
SCOPE_NONE = "none"
_CACHE: Dict[tuple, Dict[str, Any]] = {}


def _sha256_text(text: str) -> str:
    return _HASH_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return _HASH_PREFIX + hashlib.sha256(data).hexdigest()


def _unwrap(func: Any) -> Any:
    """Peel decorators and JIT wrappers off *func* to reach the defined Python."""
    seen = set()
    current = func
    while True:
        marker = id(current)
        if marker in seen:  # pragma: no cover — defensive against a wrapper cycle
            return current
        seen.add(marker)

        py_func = getattr(current, "py_func", None)
        if py_func is not None and callable(py_func):
            current = py_func
            continue

        wrapped = getattr(current, "__wrapped__", None)
        if wrapped is not None and callable(wrapped):
            current = wrapped
            continue

        return current


def _module_file_hash(
    target: Any,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """``(module_hash, module_file, reason)`` for the file *target* is defined in."""
    try:
        path = inspect.getfile(target)
    except (TypeError, OSError) as e:
        return None, None, f"module file not resolvable: {e}"

    try:
        data = Path(path).read_bytes()
    except OSError as e:
        return None, path, f"module file unreadable: {e}"

    return _sha256_bytes(data), path, None


def fingerprint_callable(
    func: Callable,
    *,
    module: Optional[str] = None,
    function: Optional[str] = None,
) -> Dict[str, Any]:
    """Hash the source of *func*, and of the file it was defined in."""
    target = _unwrap(func)

    declared_module = module or getattr(target, "__module__", None) or "?"
    declared_function = function or getattr(target, "__qualname__", None) or "?"

    cache_key = (declared_module, declared_function)
    cached = _CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)

    record: Dict[str, Any] = {
        "module": declared_module,
        "function": declared_function,
        "algorithm": ALGO_SOURCE,
        "scope": SCOPE_NONE,
        "source_hash": None,
        "module_hash": None,
        "module_file": None,
        "degraded_reason": None,
    }

    module_hash, module_file, module_reason = _module_file_hash(target)
    record["module_hash"] = module_hash
    record["module_file"] = module_file

    try:
        source = inspect.getsource(target)
    except (OSError, TypeError) as e:
        record["degraded_reason"] = f"source unavailable: {e}"
        record["scope"] = SCOPE_MODULE if module_hash else SCOPE_NONE
        if module_reason and not module_hash:
            record["degraded_reason"] = f"{record['degraded_reason']}; {module_reason}"
        logger.debug(
            "No source for '{}.{}': {} — certificate records a degraded code fingerprint",
            declared_module,
            declared_function,
            e,
        )
    else:
        record["source_hash"] = _sha256_text(source)
        record["scope"] = SCOPE_FUNCTION
        if module_reason:
            record["degraded_reason"] = module_reason

    _CACHE[cache_key] = dict(record)
    return record


def function_source_hash(source: str, function: str) -> Optional[str]:
    """The ``source_hash`` a run records for the top-level *function* of *source*,
    computed from the file's text without importing it (None when it is not there).

    The same lines :func:`fingerprint_callable` hashes: from the first decorator, to
    the end of the block as :func:`inspect.getblock` (so ``inspect.getsource``) reads
    it, trailing comments of the body included. A platform compares the two to tell a
    node whose code changed since its last run.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    lines = source.splitlines(keepends=True)
    found = None
    # The last definition wins, as in the imported module.
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function:
            found = node
    if found is None:
        return None
    start = min([d.lineno for d in found.decorator_list] + [found.lineno])
    return _sha256_text("".join(inspect.getblock(lines[start - 1 :])))


def fingerprint_module(module_path: str) -> Dict[str, Any]:
    """Hash an importable module by file, for code named in config rather than called."""
    record: Dict[str, Any] = {
        "module": module_path,
        "function": None,
        "algorithm": ALGO_SOURCE,
        "scope": SCOPE_MODULE,
        "source_hash": None,
        "module_hash": None,
        "module_file": None,
        "degraded_reason": None,
    }

    import sys

    mod = sys.modules.get(module_path)
    if mod is None:
        record["scope"] = SCOPE_NONE
        record["degraded_reason"] = "module not imported at certificate time"
        return record

    module_hash, module_file, reason = _module_file_hash(mod)
    record["module_hash"] = module_hash
    record["module_file"] = module_file
    if reason:
        record["scope"] = SCOPE_NONE
        record["degraded_reason"] = reason
    return record


def clear_cache() -> None:
    """Drop memoized fingerprints. For tests that rewrite a module on disk."""
    _CACHE.clear()
