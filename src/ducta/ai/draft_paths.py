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

Where a draft may put files, and which file an answer's block belongs to.

A draft is a file on disk anyone could edit and a model's answer is text: both
are held to these rules (no file outside the project, none that shadows a
standard or installed module, none Python runs on its own, the pipelines folder
only for pipelines) before anything is validated or written. Split out of
:mod:`ducta.ai.builder`, which still exports these names.
"""

from __future__ import annotations

import functools
import sys
from pathlib import Path, PurePosixPath
from typing import FrozenSet, List, Optional, Set

import yaml  # type: ignore[import-untyped]

from ducta.ai.context import SKIP_DIRS
from ducta.ai.loop import NEW, REWRITE, ParsedAnswer, Scope
from ducta.project_store.code_index import RUN_REFERENCE, code_folder
from ducta.setting.project.loader import PIPELINES_DIR

#: Python runs these on its own (pytest, site, packaging): a draft never adds one.
_AUTO_RUN = {"conftest.py", "sitecustomize.py", "usercustomize.py", "setup.py", "noxfile.py"}

_STDLIB: FrozenSet[str] = frozenset(getattr(sys, "stdlib_module_names", ()))


@functools.lru_cache(maxsize=1)
def _installed() -> FrozenSet[str]:
    """Top-level names of the installed packages."""
    try:
        from importlib.metadata import packages_distributions

        return frozenset(packages_distributions())
    except Exception:  # noqa: BLE001 — without metadata, the standard library still counts
        return frozenset()


def _shadows(root: Path, p: PurePosixPath) -> Optional[str]:
    """The module a new file at *p* would hide on import, if any.

    A new top-level module or package would hide the standard library or an
    installed package of the same name; a module inside a package hides only
    the standard library (when that folder is on ``sys.path``).
    """
    top = p.parts[0] if len(p.parts) > 1 else p.stem
    if not (root / p.parts[0]).exists() and (top in _STDLIB or top in _installed()):
        return top
    if p.stem != "__init__" and p.stem in _STDLIB:
        return p.stem
    return None


def is_pipeline_file(rel: str) -> bool:
    p = PurePosixPath(rel)
    # A module may live in pipelines/ too, when the project keeps its code there.
    return bool(p.parts) and p.parts[0] == PIPELINES_DIR and p.suffix != ".py"


def outside_project(root: Path, rel: str) -> Optional[str]:
    """Why *rel* is not a file inside the project, or ``None``."""
    p = PurePosixPath(rel)
    if not p.parts or p.name in ("", "."):
        return f"'{rel}' is not a file path"
    if p.is_absolute() or ".." in p.parts:
        return f"{rel}: paths must be inside the project"
    # A symlinked folder must not lead out of the project either.
    if not (Path(root) / rel).resolve().is_relative_to(Path(root).resolve()):
        return f"{rel}: paths must be inside the project"
    return None


def check_path(root: Path, rel: str, scope: Scope = NEW) -> Optional[str]:
    """Why *rel* may not be written by a draft, or ``None``."""
    why = outside_project(root, rel)
    if why:
        return why
    p = PurePosixPath(rel)
    if rel in scope.editable:
        return None
    in_code_folder = p.suffix == ".py" and p.parts[0] == PIPELINES_DIR and _is_package(root, p)
    if p.parts[0] == PIPELINES_DIR and not in_code_folder:
        if scope.access == REWRITE:
            return f"{rel}: only {', '.join(sorted(scope.editable))} may change in this fix"
        if len(p.parts) != 2 or p.suffix not in (".yaml", ".yml"):
            return f"{rel}: a pipeline file is pipelines/<name>.yaml"
    elif p.suffix == ".py":
        if any(part in SKIP_DIRS or part.startswith(".") for part in p.parts[:-1]):
            return f"{rel}: code goes in the project's code folder ({code_folder(root)}/)"
        if p.name in _AUTO_RUN:
            return f"{rel}: Python runs {p.name} on its own; put the code in a regular module"
        clash = _shadows(root, p)
        if clash:
            return (
                f"{rel}: '{clash}' is the name of a Python module the project imports "
                "(standard library or an installed package); choose another name"
            )
    else:
        return (
            f"{rel}: a draft may only add a pipeline file, Python modules and catalog "
            "entries (in a ```yaml catalog block)"
        )
    if (root / rel).exists():
        return f"{rel} already exists; create a new file with another name"
    return None


def _is_package(root: Path, p: PurePosixPath) -> bool:
    """Whether *p*'s folder is an existing Python package (so a module may go there)."""
    return len(p.parts) > 1 and (root.joinpath(*p.parts[:-1]) / "__init__.py").is_file()


def where_code_goes(root: Path) -> str:
    """The prompt section that names the project's code folder."""
    folder = code_folder(root)
    return (
        "# Where code goes\n"
        f"New modules go in `{folder}/`, like the project's existing code: write "
        f"```python file={folder}/<module>.py and set `run: {folder}.<module>:<function>`."
    )


def modules_run_by(root: Path, pipeline_text: str) -> Set[str]:
    """Project-relative ``.py`` paths a pipeline file's nodes run.

    The modules of its ``run:`` references, and of its streams' transforms
    (``stream.transform.module``), which hold a stream node's code.
    """
    from ducta.project_store.code_index import module_file

    modules = set(RUN_REFERENCE.findall(pipeline_text)) | _transform_modules(pipeline_text)
    return {
        module_file(root, module).relative_to(root).as_posix()
        for module in modules
        if all(module.split("."))  # not "src..m" nor ".m"
    }


def _transform_modules(pipeline_text: str) -> Set[str]:
    import yaml  # type: ignore[import-untyped]

    try:
        doc = yaml.safe_load(pipeline_text)
    except yaml.YAMLError:
        return set()
    nodes = doc.get("nodes") if isinstance(doc, dict) else None
    out: Set[str] = set()
    for spec in nodes.values() if isinstance(nodes, dict) else ():
        stream = spec.get("stream") if isinstance(spec, dict) else None
        transform = stream.get("transform") if isinstance(stream, dict) else None
        module = transform.get("module") if isinstance(transform, dict) else None
        if isinstance(module, str) and module.replace(".", "").replace("_", "").isalnum():
            out.add(module)
    return out


def _new_modules(root: Path, answer: ParsedAnswer) -> Set[str]:
    """Modules the answer's pipeline runs that do not exist yet."""
    out: Set[str] = set()
    for rel, text in answer.files.items():
        if is_pipeline_file(rel):
            out |= {m for m in modules_run_by(root, text) if not (root / m).exists()}
    return out


def place_unnamed(root: Path, answer: ParsedAnswer, scope: Scope = NEW) -> List[str]:
    """Give unnamed blocks the file their content implies; why not, for the rest."""
    problems: List[str] = []
    python: List[str] = []
    for lang, body in answer.unnamed:
        if lang in ("python", "py"):
            python.append(body)
            continue
        try:
            data = yaml.safe_load(body)
        except yaml.YAMLError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("nodes"), dict) and data["nodes"]:
            if not any(is_pipeline_file(r) for r in answer.files):
                own = sorted(r for r in scope.editable if is_pipeline_file(r))
                first = next(iter(data["nodes"]))
                answer.files[own[0] if own else f"{PIPELINES_DIR}/{first}.yaml"] = body
            continue
        if isinstance(data, dict) and data and all("." in str(k) for k in data):
            answer.catalog = ((answer.catalog or "") + "\n" + body).strip() + "\n"
            continue
        problems.append(
            "A ```" + (lang or "") + " block has no file name: start every block with "
            "```yaml file=pipelines/<name>.yaml, ```yaml catalog or "
            f"```python file={code_folder(root)}/<module>.py"
        )
    if python:
        targets = sorted(_new_modules(root, answer)) or sorted(
            r for r in scope.editable if r.endswith(".py")
        )
        if len(targets) == 1:
            answer.files[targets[0]] = "\n\n".join(python)
        else:
            folder = code_folder(root)
            problems.append(
                "The Python block has no file name and the pipeline's `run:` does not point to "
                "exactly one NEW module. Put new functions in a new module, set `run: "
                f"{folder}.<new_module>:<function>`, and start the block with "
                f"```python file={folder}/<new_module>.py"
            )
    return problems
