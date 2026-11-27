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

See what a project resolves to, and why: show, explain, diff, convert.

A project is built from layers: the files, the pipeline templates they extend,
``defaults``, and the active environment's overrides. These functions run the
same steps as the loader and report each layer, so "why is
``max_parallel_nodes`` 8 in prod?" has an answer with a file and a line.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml  # type: ignore[import-untyped]

from ducta import state
from ducta.setting.project import files as pf
from ducta.setting.project.defaults import resolve_extends
from ducta.setting.project.loader import (
    CATALOG_DIR,
    PIPELINES_DIR,
    PROFILES_STEM,
    QUALITY_DIR,
    ProjectConfigError,
    apply_environment,
    environment_overrides,
    project_tree,
    read_project,
    resolve_path,
    visible_in,
)
from ducta.setting.utils import leaves

#: Marks "no such key", which is different from a key whose value is null.
MISSING = object()

#: Keys of ``ducta.yaml`` that are consumed while loading and mean nothing after it.
_CONSUMED = ("defaults",)


# ── show ─────────────────────────────────────────────────────────────────────


def resolved_tree(root: Path, env: Optional[str], pipeline: Optional[str] = None) -> Dict[str, Any]:
    """The project for ``env`` with templates, defaults and overrides applied.

    With ``pipeline``: only that pipeline, and only the datasets its nodes touch.
    """
    tree = copy.deepcopy(apply_environment(read_project(root), env))
    for key in _CONSUMED:
        tree.pop(key, None)
    for doc in tree["pipelines"].values():
        if isinstance(doc, dict):
            doc.pop("defaults", None)
    if pipeline is None:
        return tree
    if pipeline not in tree["pipelines"]:
        known = ", ".join(sorted(tree["pipelines"])) or "none"
        raise ProjectConfigError([f"no pipeline '{pipeline}' (defined: {known})"])
    doc = tree["pipelines"][pipeline]
    tree["pipelines"] = {pipeline: doc}
    touched = _datasets_of(doc)
    tree["catalog"] = {k: v for k, v in tree["catalog"].items() if k in touched}
    return tree


def _datasets_of(pipeline: Dict[str, Any]) -> set:
    names: set = set()
    for node in (pipeline.get("nodes") or {}).values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or []
        names.update(inputs.values() if isinstance(inputs, dict) else inputs)
        names.update(node.get("outputs") or [])
    return names


def quality_plan(root: Path, env: Optional[str], pipeline: Optional[str] = None) -> Dict[str, Any]:
    """What each node checks, before anything runs: per input, the block that applies
    (the node's ``input_checks``, else the dataset's contract, else the ML default) and
    per output the node's ``quality`` — each with its checks (a profile's first), its
    gate (the node's over ``settings.quality.gate``) and the ``file:line`` it comes from.
    """
    from ducta.setting.project.loader import validate_project
    from ducta.setting.project.schema import StreamNode, TransformNode

    project = validate_project(root, env)
    settings = project.project.settings
    quality_settings = settings.get("quality") or {}
    profiles = quality_settings.get("profiles") or {}
    global_gate = quality_settings.get("gate") or None
    ml_floor = settings.get("ml_default_sanity_checks", True) is not False
    where = project.where

    def describe(block: Any, origin: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {"from": origin}
        if not block.enabled:
            out["enabled"] = False
            return out
        names: List[str] = []
        profile = profiles.get(block.profile or "") if block.profile else None
        if isinstance(profile, dict):
            out["profile"] = block.profile
            names += [
                f"{n} (profile)" for n in (profile.get("checks") or {}) if n not in block.checks
            ]
        names += list(block.checks)
        out["checks"] = names
        gate = block.gate.model_dump(exclude_none=True) if block.gate else {}
        if global_gate:
            out["gate"] = {**global_gate, **gate}
            out["gate_from"] = (
                "this block over settings.quality.gate" if gate else "settings.quality.gate"
            )
        elif gate:
            out["gate"] = gate
        else:
            out["gate"] = "none — a failing error-severity check fails the node"
        return out

    plan: Dict[str, Any] = {}
    for pname, pipe in project.pipelines.items():
        if pipeline is not None and pname != pipeline:
            continue
        nodes: Dict[str, Any] = {}
        for nname, node in pipe.nodes.items():
            base = ("pipelines", pname, "nodes", nname)
            entry: Dict[str, Any] = {}
            if isinstance(node, TransformNode):
                params = node.inputs if isinstance(node.inputs, dict) else {}
                pairs = list(params.items()) or [(ds, ds) for ds in node.inputs]
                inputs: Dict[str, Any] = {}
                any_block = False
                for param, ds in pairs:
                    label = ds if param == ds else f"{param} ({ds})"
                    own = node.input_checks.get(param) or node.input_checks.get(ds)
                    contract = getattr(project.catalog.get(ds), "quality", None)
                    if own is not None:
                        key = param if param in node.input_checks else ds
                        at = where.get((*base, "input_checks", key), "?")
                        inputs[label] = describe(own, f"input_checks ({at})")
                        any_block = True
                    elif contract is not None:
                        at = where.get(("catalog", ds, "quality"), "?")
                        inputs[label] = describe(contract, f"contract of {ds} ({at})")
                        any_block = True
                    else:
                        inputs[label] = "not checked"
                if not any_block and pipe.type == "ml" and ml_floor and inputs:
                    inputs = {
                        k: "empty_dataset (ML default: settings.ml_default_sanity_checks)"
                        for k in inputs
                    }
                if inputs:
                    entry["inputs"] = inputs
            elif isinstance(node, StreamNode):
                entry["inputs"] = "streams: input checks do not run on stream nodes"
            if node.quality is not None:
                at = where.get((*base, "quality"), "?")
                output = describe(node.quality, at)
                output["runs_on"] = (
                    "every micro-batch" if isinstance(node, StreamNode) else "what the node returns"
                )
                entry["output"] = output
            else:
                entry["output"] = "not checked"
            nodes[nname] = entry
        plan[pname] = nodes
    if pipeline is not None and pipeline not in plan:
        raise ValueError(f"no pipeline '{pipeline}'")
    return plan


def _search_plan(
    root: Path, declared: Any, settings: Dict[str, Any], hyperparams: Dict[str, Any]
) -> Dict[str, Any]:
    """What ``ducta start --search`` would run, read from the search file: how many runs,
    ranked how, over which parameters, and what every run keeps from ``hyperparams``."""
    from ducta.mlrun.hyperparams import HyperparamConfigError, load_hyperparams_config

    if isinstance(declared, dict):
        path, key = declared.get("path"), declared.get("key")
    else:
        path, key = settings.get("hyperparams_config_path"), declared
    if not path or not key:
        return {"error": "hyperparams_config names no file: set hyperparams_config_path"}
    file = Path(str(path))
    file = file if file.is_absolute() else Path(root) / file
    where = f"{path}:{key}"
    if not file.is_file():
        return {"from": where, "error": f"{path} does not exist"}
    try:
        config = load_hyperparams_config(str(file), pipeline_key=str(key))
    except (HyperparamConfigError, ValueError) as e:
        return {"from": where, "error": str(e)}
    if config is None:
        return {"from": where, "error": f"'{key}' is not a key of {path}"}
    plan: Dict[str, Any] = {"from": where, "algorithm": config.algorithm}
    if config.algorithm == "grid":
        grids = config.build_param_grid()
        grids = grids if isinstance(grids, list) else [grids]
        total = 0
        for grid in grids:
            count = 1
            for values in grid.values():
                count *= len(values)
            total += count
        plan["runs"] = f"{total} (every combination)"
    else:
        plan["runs"] = config.n_trials
    metric = config.objective.get("metric")
    if metric and config.direction:
        plan["objective"] = f"{metric} ({config.direction})"
    else:
        plan["objective"] = (
            "not set — --search, and a --sweep ranked by a metric, refuse to start "
            "without objective: {metric, type}"
        )
    plan["cv_folds"] = config.cv_folds
    plan["searched"] = sorted(config.search_space)
    kept = {k: v for k, v in hyperparams.items() if k not in config.search_space}
    if kept:
        plan["kept_from_hyperparams"] = kept
    advice = config.advice()
    if advice:
        plan["warnings"] = advice
    return plan


def ml_plan(root: Path, env: Optional[str], pipeline: Optional[str] = None) -> Dict[str, Any]:
    """What each ML node will be given, resolved the way the engine resolves it.

    Per pipeline with ML in it (``type: ml`` or ``hybrid``, or a node with an
    ``ml_stage`` or a ``split``), per node: its stage; the split it receives and where
    that was declared; whether it is bound to apply it (and so fails the run if it does
    not); its hyperparameters after merging pipeline < node; and its model
    version (node, else pipeline, else ``settings.default_model_version``); and the
    registered model a serving node scores with, as declared. A run's
    ``--hyperparams`` / ``--model-version`` go on top of these.
    """
    from ducta.core.ml_contract import effective_split, must_apply_split, node_stage
    from ducta.setting.project.loader import validate_project

    project = validate_project(root, env)
    settings = project.project.settings
    enforcement = "warn" if settings.get("split_enforcement") == "warn" else "error"
    out: Dict[str, Any] = {}
    for pname, pipe in project.pipelines.items():
        if pipeline is not None and pname != pipeline:
            continue
        nodes = {n: node.model_dump(exclude_none=True) for n, node in pipe.nodes.items()}
        is_ml = pipe.type in ("ml", "hybrid") or any(
            cfg.get("ml_stage") or cfg.get("split") for cfg in nodes.values()
        )
        if not is_ml:
            continue
        entry: Dict[str, Any] = {"type": pipe.type, "split_enforcement": enforcement}
        if pipe.split:
            entry["split"] = pipe.split
        if pipe.hyperparams_config:
            entry["hyperparams_config"] = pipe.hyperparams_config
            entry["search"] = _search_plan(
                root, pipe.hyperparams_config, settings, pipe.hyperparams or {}
            )
        planned: Dict[str, Any] = {}
        for nname, cfg in nodes.items():
            if cfg.get("kind", "transform") != "transform":
                continue
            split, source = effective_split(cfg, pipe.split)
            hyper = {**(pipe.hyperparams or {}), **(cfg.get("hyperparams") or {})}
            version = (
                cfg.get("model_version")
                or pipe.model_version
                or settings.get("default_model_version")
            )
            item: Dict[str, Any] = {"ml_stage": node_stage(cfg) or "none"}
            if split:
                item["split"] = split
                item["split_from"] = source
                item["must_apply_split"] = must_apply_split(cfg, pipe.split)
            if hyper:
                item["hyperparams"] = hyper
            if version:
                item["model_version"] = version
            if cfg.get("model"):
                # As declared: which version a stage names is only known at run start.
                item["model"] = cfg["model"]
                if not cfg.get("run"):
                    item["run"] = "built-in scorer"
            planned[nname] = item
        entry["nodes"] = planned
        out[pname] = entry
    if pipeline is not None and pipeline not in out:
        if pipeline not in project.pipelines:
            raise ProjectConfigError([f"there is no pipeline '{pipeline}'"])
        out[pipeline] = {"type": project.pipelines[pipeline].type, "nodes": {}}
    return out


def dump(data: Any, fmt: str, schema: Optional[str] = None) -> str:
    """``data`` as ``yaml``, ``toml`` or ``json`` text (``schema``: the editor schema to name)."""
    if fmt == "json":
        body = {"$schema": schema, **data} if schema and isinstance(data, dict) else data
        return json.dumps(body, indent=2, ensure_ascii=False, default=str) + "\n"
    if fmt == "toml":
        import tomli_w

        header = f"#:schema {schema}\n" if schema else ""
        return header + tomli_w.dumps(_without_none(data))
    header = f"# yaml-language-server: $schema={schema}\n" if schema else ""
    text: str = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)
    return header + text


def _without_none(value: Any, key: str = "") -> Any:
    """TOML has no null: a key set to null is the same as a key left out.

    The exception is a template's required parameter, which is declared as null
    and is written as ``"<required>"`` instead.
    """
    from ducta.setting.project.defaults import REQUIRED

    if isinstance(value, dict):
        return {
            k: (REQUIRED if v is None and key == "params" else _without_none(v, k))
            for k, v in value.items()
            if v is not None or key == "params"
        }
    if isinstance(value, list):
        return [_without_none(v) for v in value if v is not None]
    return value


# ── diff ─────────────────────────────────────────────────────────────────────


def diff_trees(a: Dict[str, Any], b: Dict[str, Any]) -> List[Tuple[str, Any, Any]]:
    """``(path, value in a, value in b)`` for every leaf that differs (``MISSING`` when absent)."""
    left, right = leaves(a), leaves(b)
    changes = []
    for path in sorted(set(left) | set(right)):
        before, after = left.get(path, MISSING), right.get(path, MISSING)
        if before != after:
            changes.append((".".join(path), before, after))
    return changes


# ── explain ──────────────────────────────────────────────────────────────────


@dataclass
class Layer:
    """One step in how a value came to be."""

    name: str
    value: Any
    at: Optional[str] = None


@dataclass
class Explanation:
    path: List[str]
    found: bool
    value: Any = None
    layers: List[Layer] = field(default_factory=list)


def _get(tree: Any, path: List[str]) -> Any:
    node = tree
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return MISSING
        node = node[key]
    return node


def _where(where: Dict[Tuple[str, ...], str], path: List[str]) -> Optional[str]:
    """The best known ``file:line`` for ``path`` in the base files."""
    if not path:
        return None
    head, rest = path[0], path[1:]
    keys = (("catalog", *rest),) if head == "catalog" else None
    if head == "pipelines":
        keys = (("pipelines", *rest),)
    candidates = keys[0] if keys else ("project", *path)
    # the position of the deepest prefix of the path that the file names
    for end in range(len(candidates), 0, -1):
        found = where.get(tuple(candidates[:end]))
        if found:
            return found
    return None


def explain(root: Path, dotted: str, env: Optional[str] = None) -> Explanation:
    """Where the value at ``dotted`` (e.g. ``settings.max_parallel_nodes``) comes from."""
    root = Path(root)
    raw = read_project(root, expand=False)
    expanded = read_project(root)
    base_raw = project_tree(raw)
    expanded_tree = project_tree(expanded)

    templated, _ = resolve_extends(root, copy.deepcopy(raw.pipelines), pf.load)
    templated_tree = {**base_raw, "pipelines": templated}
    final = apply_environment(expanded, env)
    path = resolve_path(final, dotted)

    explanation = Explanation(path=path, found=_get(final, path) is not MISSING)
    explanation.value = None if not explanation.found else _get(final, path)

    name, overrides = environment_overrides(expanded, env, expanded_tree)
    stages: List[Tuple[str, Dict[str, Any], Optional[str]]] = [
        ("file", base_raw, _where(raw.where, path)),
        ("template", templated_tree, None),
        ("defaults", expanded_tree, None),
    ]
    if name is not None:
        stages.append(
            (f"environments.{name}", final, _override_position(expanded, name, path, expanded_tree))
        )

    previous: Any = MISSING
    for label, tree, at in stages:
        value = _get(tree, path)
        if value is MISSING or value == previous:
            continue
        if label == "template":
            ref = (raw.pipelines.get(path[1]) or {}).get("extends") if len(path) > 1 else None
            label = f"template {ref}" if ref else "template"
        explanation.layers.append(Layer(label, value, at))
        previous = value
    return explanation


def _override_position(
    located: Any, env_name: str, path: List[str], tree: Dict[str, Any]
) -> Optional[str]:
    """The line of the ``environments.<env>`` key that sets ``path`` (or one above it)."""
    block = (located.project.get("environments") or {}).get(env_name) or {}
    for key in block:
        target = resolve_path(tree, key) if "." in key else [key]
        if path[: len(target)] == target or target[: len(path)] == path:
            at = located.where.get(("project", "environments", env_name, key))
            return str(at) if at else None
    at = located.where.get(("project", "environments", env_name))
    return str(at) if at else None


# ── convert ──────────────────────────────────────────────────────────────────


def convert_project(root: Path, target: Path, fmt: str) -> List[Path]:
    """Write the project's configuration files to ``target`` as ``fmt``.

    Only ``ducta.*``, ``catalog.*``, ``catalog/``, ``quality/profiles.*``, ``pipelines/`` and
    ``templates/`` are
    converted (their comments cannot be carried over); the Python and the data
    stay where they are. The editor schemas are written next to them.
    """
    from ducta.setting.project.decompile import write_schemas

    root, target = Path(root), Path(target)
    if target.exists() and any(target.iterdir()):
        raise ProjectConfigError([f"{target} is not empty; convert into a new directory"])
    ext = f".{fmt}"
    written: List[Path] = []
    schemas = state.SCHEMA_DIR
    sources: List[Tuple[Path, str]] = []
    for stem, kind in (("ducta", "project"), ("catalog", "catalog")):
        sources += [(f, kind) for f in pf.find_files(root, stem)]
    profiles = pf.find_files(root / QUALITY_DIR, PROFILES_STEM)
    sources += [(f, "profiles") for f in profiles]
    for folder, kind in (
        (CATALOG_DIR, "catalog"),
        (PIPELINES_DIR, "pipeline"),
        ("templates", "pipeline"),
    ):
        base = root / folder
        if base.is_dir():
            sources += [
                (p, kind)
                for p in sorted(base.rglob("*"))
                if p.is_file() and p.suffix.lower() in pf.SUFFIXES and visible_in(p, base)
            ]
    for source, kind in sources:
        relative = source.relative_to(root).with_suffix(ext)
        depth = "../" * (len(relative.parts) - 1)
        out = target / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            dump(pf.load(source), fmt, f"{depth}{schemas}/{kind}.json"), encoding="utf-8"
        )
        written.append(out)
    write_schemas(target)
    return written
